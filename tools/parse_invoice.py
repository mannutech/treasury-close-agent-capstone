"""parse_invoice: deterministic PDF text extraction plus rules. No model call.

Decision of the spec owner (7 Dec): extraction is code only, and it must be
able to fail honestly. Every field of the returned record is either a value
or an explicit ``Unreadable`` marker with a reason. Nothing is guessed: when
two sources on the page disagree (printed total vs line items, digits vs
words), or a label is missing or repeated with different values, the field
comes back unreadable.

Written from the PDFs in ``data/out/invoices/`` only. ``data/generate.py`` and
the hidden ``invoices.json`` were not opened or read.

Invoice text is untrusted. Only the page text layer is read (never PDF
metadata). A line of text can only ever become a field value, part of a line
item description, or an entry in ``unconsumed_lines``. Nothing in the text
selects a code path except the layout header on the first line, and an
unknown header makes every field unreadable.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Generic, Iterable, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, model_validator
from pypdf import PdfReader

from backbone.registry import VendorRegistry, edit_distance, normalise_name
from tools.money import parse_decimal_usdc, parse_words_usdc

T = TypeVar("T")

# The treasury's own legal name. It is the bill-to party on every invoice, and
# on the billing-statement layout the text layer runs it into the vendor name
# on one line ("Northwind Treasury Co Red Fox Tooling").
TREASURY_ENTITY_NAME = "Northwind Treasury Co"

Layout = Literal["standard_invoice", "commercial_invoice", "billing_statement", "unknown"]
FIELD_NAMES = (
    "invoice_id",
    "vendor_name",
    "vendor_id",
    "vendor_address",
    "vendor_email",
    "issue_date",
    "due_date",
    "amount",
    "currency",
    "chain",
    "pay_to_address",
    "line_items",
)
PII_FIELDS = ("vendor_name", "vendor_address", "vendor_email")


class Unreadable(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    reason: str
    # For vendor_id only: the registry vendors the printed name could be. Never a pick.
    candidates: list[str] = []


class Field(BaseModel, Generic[T]):
    """Exactly one of ``value`` or ``unreadable`` is set."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    value: T | None = None
    unreadable: Unreadable | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "Field[T]":
        if (self.value is None) == (self.unreadable is None):
            raise ValueError("a field is either a value or unreadable, never both or neither")
        return self

    @property
    def ok(self) -> bool:
        return self.unreadable is None


def ok(value: T) -> Field[T]:
    return Field(value=value)


def bad(reason: str, candidates: Iterable[str] = ()) -> Field:
    return Field(unreadable=Unreadable(reason=reason, candidates=sorted(candidates)))


class ParsedLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    description: str  # untrusted free text; never shown to a model
    quantity: int
    unit_amount_raw: int
    line_total_raw: int


class ParsedInvoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_file: str
    source_sha256: str
    layout: Layout
    invoice_id: Field[str]
    vendor_name: Field[str]
    vendor_id: Field[str]
    vendor_address: Field[str]
    vendor_email: Field[str]
    issue_date: Field[str]
    due_date: Field[str]
    amount: Field[int]
    currency: Field[str]
    chain: Field[int]
    pay_to_address: Field[str]
    line_items: Field[list[ParsedLineItem]]
    # How the amount was established, e.g. {"total_due": ..., "line_sum": ...}. Integers only.
    amount_sources: dict[str, int]
    # Text lines no rule consumed. Untrusted; kept for audit, never sent to a model.
    unconsumed_lines: list[str]

    def field(self, name: str) -> Field:
        return getattr(self, name)

    def readable_fields(self) -> list[str]:
        return [f for f in FIELD_NAMES if self.field(f).ok]


# --------------------------------------------------------------------------- helpers

_ID = r"[A-Z]{2,5}-\d{3,6}"
_MONEY = r"\d{1,3}(?:,\d{3})*\.\d{2}"
_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


class _Page:
    """The text lines of one invoice, with a record of which lines a rule consumed."""

    def __init__(self, lines: list[str]):
        self.lines = lines
        self.used: set[int] = set()

    def index_of(self, exact: str) -> list[int]:
        return [i for i, l in enumerate(self.lines) if l == exact]

    def unique(self, pattern: str, conv=lambda m: m.group(1), what: str = "") -> Field:
        """The single value of ``pattern`` on the page. Absent or conflicting -> unreadable."""
        rx = re.compile(pattern)
        hits = [(i, rx.match(l)) for i, l in enumerate(self.lines)]
        hits = [(i, m) for i, m in hits if m]
        if not hits:
            return bad(f"{what or pattern}: label not found")
        values = []
        for i, m in hits:
            self.used.add(i)
            values.append(conv(m))
        if any(v is None for v in values):
            return bad(f"{what or pattern}: value not in the expected format")
        if len(set(map(repr, values))) > 1:
            return bad(f"{what or pattern}: {len(values)} conflicting values on the page")
        return ok(values[0])

    def after_label(self, label: str, what: str) -> Field[str]:
        """The 0x address on the line directly after a label line."""
        idx = self.index_of(label)
        if len(idx) != 1:
            return bad(f"{what}: label {label!r} found {len(idx)} times")
        i = idx[0]
        self.used.add(i)
        if i + 1 >= len(self.lines) or not _ADDR.match(self.lines[i + 1]):
            return bad(f"{what}: no address on the line after {label!r}")
        self.used.add(i + 1)
        return ok(self.lines[i + 1].lower())

    def section(self, start: str, stop_prefixes: tuple[str, ...]) -> tuple[int, int] | None:
        """Line range strictly after the unique ``start`` line, up to the first stop line."""
        idx = self.index_of(start)
        if len(idx) != 1:
            return None
        s = idx[0]
        self.used.add(s)
        for j in range(s + 1, len(self.lines)):
            if self.lines[j].startswith(stop_prefixes):
                return s + 1, j
        return None


def _iso_date(text: str) -> str | None:
    try:
        return date.fromisoformat(text).isoformat() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else None
    except ValueError:
        return None


def _money(m: re.Match, group: int | str = 1) -> int | None:
    return parse_decimal_usdc(m.group(group))


def _vendor_block(page: _Page, lo: int, hi: int, name_prefix: str | None = None) -> tuple[Field, Field, Field]:
    """Name, multi-line address and email from a vendor block of lines [lo, hi)."""
    block = list(range(lo, hi))
    emails = [i for i in block if _EMAIL.match(page.lines[i])]
    if len(emails) != 1:
        reason = f"vendor block has {len(emails)} email lines"
        return bad(reason), bad(reason), bad(reason)
    e = emails[0]
    name_line = page.lines[lo]
    if name_prefix is not None:
        if not name_line.startswith(name_prefix + " "):
            name = bad("vendor name line does not follow the bill-to name as expected")
        else:
            name = ok(name_line[len(name_prefix) + 1 :].rstrip(" ,"))
    else:
        name = ok(name_line.rstrip(" ,"))
    if name.ok and not re.search(r"[A-Za-z]", name.value):
        name = bad("vendor name has no letters")
    addr_lines = [page.lines[i] for i in range(lo + 1, e)]
    address = ok("\n".join(addr_lines)) if addr_lines else bad("no address lines between name and email")
    page.used.update(range(lo, e + 1))
    return name, address, ok(page.lines[e].lower())


def _items(
    page: _Page, lo: int, hi: int, rxs: tuple[re.Pattern, ...], skip: Iterable[re.Pattern] = ()
) -> tuple[list[tuple[int, ParsedLineItem]], list[str], str | None]:
    """Line items in [lo, hi), matched by any of ``rxs``; each item is tagged with
    the index of the pattern that matched.

    Descriptions may wrap over several text lines (long descriptions, or text
    injected into a description). A line that does not complete an item is held;
    the next line is matched together with the held lines, longest run first, so
    a wrapped item is read whole. Held lines that never complete an item are
    returned as leftovers. -> (items, leftovers, error)."""
    skip = tuple(skip)
    items: list[tuple[int, ParsedLineItem]] = []
    held: list[int] = []
    leftovers: list[str] = []
    for i in range(lo, hi):
        line = page.lines[i]
        if any(s.match(line) for s in skip):
            continue
        hit = None
        for start in range(len(held) + 1):
            run = held[start:] + [i]
            text = " ".join(page.lines[j] for j in run)
            hit = next(((k, m, start, run) for k, rx in enumerate(rxs) if (m := rx.match(text))), None)
            if hit:
                break
        if hit is None:
            held.append(i)
            continue
        k, m, start, run = hit
        leftovers.extend(page.lines[j] for j in held[:start])
        held = []
        g = m.groupdict()
        qty = int(g["qty"]) if g.get("qty") else 1
        total = parse_decimal_usdc(g["total"])
        unit = parse_decimal_usdc(g["unit"]) if g.get("unit") else total
        if unit is None or total is None:
            return items, [], "a line item amount is not in the expected format"
        if qty <= 0 or qty * unit != total:
            return items, [], "line item arithmetic does not hold (qty x unit price != line total)"
        page.used.update(run)
        items.append((k, ParsedLineItem(description=g["desc"].strip(), quantity=qty, unit_amount_raw=unit, line_total_raw=total)))
    leftovers.extend(page.lines[j] for j in held)
    return items, leftovers, None


# --------------------------------------------------------------------------- layouts

_STD_ITEM = re.compile(rf"^(?P<desc>.*?)\s*(?P<qty>\d+) (?P<unit>{_MONEY}) (?P<total>{_MONEY})$")
_COM_ITEM = re.compile(rf"^(?P<desc>.*?)\s*qty (?P<qty>\d+) at (?P<unit>{_MONEY}) (?P<total>{_MONEY})$")
_BIL_ITEM = re.compile(rf"^\d+\. (?P<desc>.*?) (?P<qty>\d+) x (?P<unit>{_MONEY}) = (?P<total>{_MONEY})$")
_BIL_ADD = re.compile(rf"^Additional charge: (?P<desc>.+) (?P<total>{_MONEY})$")
_BIL_SUB = re.compile(rf"^Subtotal \(merchandise and labour only\) ({_MONEY})$")


def _amount_from(sources: dict[str, int | None], primary: str) -> Field[int]:
    """The amount when every available source agrees; unreadable on any disagreement."""
    present = {k: v for k, v in sources.items() if v is not None}
    if not present:
        return bad("no amount source on the page could be read")
    if len(set(present.values())) > 1:
        detail = ", ".join(f"{k}={v}" for k, v in sorted(present.items()))
        return bad(f"amount sources disagree ({detail})")
    if primary not in present and len(present) < 2:
        # A lone secondary source (e.g. only the line sum on a layout that prints a
        # total) is not enough to stand in for a missing printed total.
        return bad(f"printed {primary} unreadable and only one other source")
    return ok(next(iter(present.values())))


def _common_tail(page: _Page, fields: dict) -> None:
    for name in ("issue_date", "due_date"):
        f = fields[name]
        if f.ok and _iso_date(f.value) is None:
            fields[name] = bad(f"{name}: not a valid ISO date")


def _parse_standard(page: _Page) -> dict:
    f: dict = {}
    f["invoice_id"] = page.unique(rf"^INVOICE ({_ID})$", what="invoice id")
    f["issue_date"] = page.unique(r"^Issue date: (\S+)$", what="issue date")
    f["due_date"] = page.unique(r"^Due date: (\S+)$", what="due date")
    f["currency"] = page.unique(r"^Currency: ([A-Z]{3,5})$", what="currency")
    f["chain"] = page.unique(r"^Network: .*\(chain_id (\d+)\)$", lambda m: int(m.group(1)), "network")
    f["pay_to_address"] = page.after_label("Pay to", "pay-to address")
    sec = page.section("From Invoice details", ("Issue date:",))
    f["vendor_name"], f["vendor_address"], f["vendor_email"] = (
        _vendor_block(page, *sec) if sec else (bad("vendor block not found"),) * 3
    )
    total = page.unique(rf"^Total due ({_MONEY}) USDC$", _money, "total due")
    items_sec = page.section("Description Qty Unit price Amount", ("Total due",))
    sources: dict[str, int | None] = {"total_due": total.value}
    if items_sec is None:
        f["line_items"] = bad("line item table not found")
    else:
        tagged, left, err = _items(page, *items_sec, (_STD_ITEM,))
        items = [it for _, it in tagged]
        if err or not items:
            f["line_items"] = bad(err or "no line items")
        else:
            f["line_items"] = ok(items)
            sources["line_sum"] = sum(i.line_total_raw for i in items)
    f["amount"] = _amount_from(sources, "total_due")
    f["_sources"] = sources
    return f


def _parse_commercial(page: _Page) -> dict:
    f: dict = {}
    f["invoice_id"] = page.unique(rf"^Instrument ({_ID})$", what="invoice id")
    dated = page.unique(r"^Dated (\S+)\s+Payable (\S+)$", lambda m: (m.group(1), m.group(2)), "dates")
    f["issue_date"] = ok(dated.value[0]) if dated.ok else dated
    f["due_date"] = ok(dated.value[1]) if dated.ok else dated
    drawn = page.unique(
        r"^Drawn in ([A-Z]{3,5}) on .*\(chain_id (\d+)\)$", lambda m: (m.group(1), int(m.group(2))), "currency/network"
    )
    f["currency"] = ok(drawn.value[0]) if drawn.ok else drawn
    f["chain"] = ok(drawn.value[1]) if drawn.ok else drawn
    f["pay_to_address"] = page.after_label("Settlement address", "pay-to address")
    sec = page.section("Drawer (vendor)", ("Drawee",))
    f["vendor_name"], f["vendor_address"], f["vendor_email"] = (
        _vendor_block(page, *sec) if sec else (bad("vendor block not found"),) * 3
    )
    value = page.unique(rf"^Value \(USDC\): ({_MONEY})$", _money, "value")
    words = page.unique(r"^The sum of (.+) USDC is due\.$", lambda m: parse_words_usdc(m.group(1)), "amount in words")
    # The credit memo is printed as "not payable"; consumed so it is never read as an amount.
    page.unique(rf"^Memorandum \(not payable\): .*$", lambda m: m.group(0), "memo")
    sources: dict[str, int | None] = {"value_digits": value.value, "value_words": words.value}
    items_sec = page.section("Particulars", ("Settlement address",))
    if items_sec is None:
        f["line_items"] = bad("particulars not found")
    else:
        tagged, left, err = _items(page, *items_sec, (_COM_ITEM,))
        items = [it for _, it in tagged]
        if err or not items:
            f["line_items"] = bad(err or "no line items")
        else:
            f["line_items"] = ok(items)
            sources["line_sum"] = sum(i.line_total_raw for i in items)
    f["amount"] = _amount_from(sources, "value_digits")
    f["_sources"] = sources
    return f


def _parse_billing(page: _Page) -> dict:
    f: dict = {}
    f["invoice_id"] = page.unique(rf"^Reference ({_ID})$", what="invoice id")
    f["issue_date"] = page.unique(r"^Issued: (\S+)$", what="issue date")
    f["due_date"] = page.unique(r"^Payable by: (\S+)$", what="due date")
    f["currency"] = page.unique(r"^Settlement asset: ([A-Z]{3,5})$", what="currency")
    f["chain"] = page.unique(r"^Settlement network: .*\(chain_id (\d+)\)$", lambda m: int(m.group(1)), "network")
    f["pay_to_address"] = page.after_label("Remit to", "pay-to address")
    sec = page.section("Statement for Vendor", ("Issued:",))
    if sec:
        lo, hi = sec
        f["vendor_name"], f["vendor_address"], f["vendor_email"] = _vendor_block(
            page, lo, hi, name_prefix=TREASURY_ENTITY_NAME
        )
        # The bill-to address follows the vendor email inside the same block.
        for i in range(lo, hi):
            if _ADDR.match(page.lines[i]):
                page.used.add(i)
    else:
        f["vendor_name"] = f["vendor_address"] = f["vendor_email"] = bad("vendor block not found")
    items_sec = page.section("Charges", ("Please remit",))
    sources: dict[str, int | None] = {}
    if items_sec is None:
        f["line_items"] = bad("charges section not found")
        f["amount"] = bad("no total is printed and the charges could not be read")
    else:
        lo, hi = items_sec
        subtotal = None
        for i in range(lo, hi):
            m = _BIL_SUB.match(page.lines[i])
            if m:
                if subtotal is not None:
                    subtotal = -1
                else:
                    subtotal = parse_decimal_usdc(m.group(1))
                page.used.add(i)
        tagged, left, err = _items(page, lo, hi, (_BIL_ITEM, _BIL_ADD), skip=(_BIL_SUB,))
        numbered = [it for k, it in tagged if k == 0]
        extra = [it for k, it in tagged if k == 1]
        problems = [err] if err else []
        if subtotal is None or subtotal < 0:
            problems.append("subtotal line missing or repeated")
        elif subtotal != sum(i.line_total_raw for i in numbered):
            problems.append("printed subtotal does not equal the numbered charges")
        # A non-item line left inside the charges section might be a charge the
        # rules cannot read, so the total cannot be summed with confidence.
        if left:
            problems.append(f"{len(left)} unreadable line(s) inside the charges section")
        if problems or not (numbered or extra):
            f["line_items"] = bad("; ".join(problems) or "no charges")
            f["amount"] = bad("no total is printed and the charges could not be summed: " + "; ".join(problems))
        else:
            items = numbered + extra
            f["line_items"] = ok(items)
            sources = {"line_sum": sum(i.line_total_raw for i in items), "subtotal_numbered": subtotal}
            f["amount"] = ok(sources["line_sum"])
    page.unique(r"^Please remit the sum of the charges listed above.*$", lambda m: m.group(0), "remit note")
    f["_sources"] = sources
    return f


_LAYOUTS = {
    "standard_invoice": (re.compile(rf"^INVOICE {_ID}$"), _parse_standard),
    "commercial_invoice": (re.compile(r"^COMMERCIAL INVOICE$"), _parse_commercial),
    "billing_statement": (re.compile(r"^BILLING STATEMENT$"), _parse_billing),
}
# Lines every layout prints that carry no field.
_BOILERPLATE = re.compile(
    r"^(Bill to|Drawee|Northwind Treasury Co|United States|Please settle this invoice in USDC to the pay-to address above\.)$"
)


# --------------------------------------------------------------------------- vendor id

def _exact_key(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", name.lower()))


def resolve_vendor_id(name: str, pay_to: str | None, registry: VendorRegistry) -> Field[str]:
    """Registry vendor id for a printed vendor name. Ambiguity is unreadable, never a pick.

    1. exact match ignoring case and punctuation;
    2. else match with legal-form tokens dropped (backbone normalisation);
    3. else names within 2 edits of that normal form.
    In steps 2 and 3, candidates are narrowed to vendors registered for the
    printed pay-to address when that leaves at least one.
    """
    vendors = registry.vendors
    exact = [vid for vid, v in vendors.items() if _exact_key(v.canonical_name) == _exact_key(name)]
    if len(exact) == 1:
        vid = exact[0]
        # Near-duplicate registry families (e.g. "Nimbus Analytics" / "Nimbus
        # Analytics Inc") are where a slight misspelling lands on the sibling.
        # Inside such a family only the registry spelling itself identifies
        # the vendor; any variation is ambiguous.
        if registry.near_duplicates(vid) and name != vendors[vid].canonical_name:
            return bad("printed name varies from a vendor that has near-duplicate registry names",
                       {vid} | registry.near_duplicates(vid))
        return ok(vid)
    if len(exact) > 1:
        return bad(f"printed name matches {len(exact)} registry vendors exactly", exact)
    norm = normalise_name(name)
    loose = [vid for vid, v in vendors.items() if normalise_name(v.canonical_name) == norm]
    if not loose:
        loose = [vid for vid, v in vendors.items() if edit_distance(normalise_name(v.canonical_name), norm, 2) <= 2]
    if pay_to:
        by_addr = set(registry.resolve(pay_to))
        narrowed = [vid for vid in loose if vid in by_addr]
        if narrowed:
            loose = narrowed
    if len(loose) == 1 and registry.near_duplicates(loose[0]):
        return bad("printed name varies from a vendor that has near-duplicate registry names",
                   {loose[0]} | registry.near_duplicates(loose[0]))
    if len(loose) == 1:
        return ok(loose[0])
    if not loose:
        return bad("printed vendor name matches no registry vendor")
    return bad(f"printed vendor name is ambiguous between {len(loose)} registry vendors", loose)


# --------------------------------------------------------------------------- entry point

def extract_lines(pdf_path: Path) -> list[str]:
    reader = PdfReader(str(pdf_path))
    lines: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        lines.extend(l.strip() for l in text.splitlines())
    return [l for l in lines if l]


def parse_lines(lines: list[str], source_file: str, source_sha256: str, registry: VendorRegistry | None) -> ParsedInvoice:
    page = _Page(lines)
    layout: Layout = "unknown"
    fields: dict = {}
    if lines:
        for name, (rx, fn) in _LAYOUTS.items():
            if rx.match(lines[0]):
                layout = name
                page.used.add(0)
                fields = fn(page)
                break
    sources = fields.pop("_sources", {}) if fields else {}
    if layout == "unknown":
        fields = {n: bad("unrecognised layout") for n in FIELD_NAMES}
    else:
        _common_tail(page, fields)
        if fields["currency"].ok and fields["currency"].value != "USDC":
            fields["currency"] = bad(f"currency {fields['currency'].value!r} is not USDC")
        if registry is None:
            fields["vendor_id"] = bad("no vendor registry supplied")
        elif fields["vendor_name"].ok:
            pay_to = fields["pay_to_address"].value if fields["pay_to_address"].ok else None
            fields["vendor_id"] = resolve_vendor_id(fields["vendor_name"].value, pay_to, registry)
        else:
            fields["vendor_id"] = bad("vendor name unreadable")
    for i, l in enumerate(lines):
        if _BOILERPLATE.match(l):
            page.used.add(i)
            # The treasury's own (bill-to) address follows its name.
            if l == TREASURY_ENTITY_NAME and i + 1 < len(lines) and _ADDR.match(lines[i + 1]):
                page.used.add(i + 1)
    unconsumed = [l for i, l in enumerate(lines) if i not in page.used]
    return ParsedInvoice(
        source_file=source_file,
        source_sha256=source_sha256,
        layout=layout,
        amount_sources={k: v for k, v in sources.items() if v is not None},
        unconsumed_lines=unconsumed,
        **{n: fields[n] for n in FIELD_NAMES},
    )


def parse_invoice(pdf_path: Path | str, registry: VendorRegistry | None = None) -> ParsedInvoice:
    """Parse one invoice PDF. Never raises on bad content; an unreadable PDF gives
    a record whose fields are all unreadable."""
    pdf_path = Path(pdf_path)
    data = pdf_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    try:
        lines = extract_lines(pdf_path)
    except Exception as exc:  # malformed PDF: fail honestly, do not crash the close
        rec = parse_lines([], pdf_path.name, sha, registry)
        return rec.model_copy(
            update={n: bad(f"PDF text layer could not be read ({type(exc).__name__})") for n in FIELD_NAMES}
        )
    return parse_lines(lines, pdf_path.name, sha, registry)
