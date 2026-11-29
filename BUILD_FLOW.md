# What we are building

One monthly close, run three ways. One agent. The rules match payments. The model only handles what the rules refuse to decide.

Direction used below: outgoing payables, the treasury paying vendor invoices. That call is still open. AWS, Postgres, and a second agent stay in the write-up only.

## The close you ship

```mermaid
flowchart TD
  inputs["One month: USDC transfers, invoice PDFs, short policy"]
  code["Code reads both. Amounts stay integers."]
  rules["Rules match on amount, payee, and window"]
  done["Clear match or clear exception"]
  stuck["Rules abstain"]
  agent["One agent. Tool loop. Step cap."]
  entry["Code computes the journal amount and writes one draft"]
  human["You approve or reject in the CLI queue"]
  endnode["Draft sits in SQLite. Nothing is posted or paid."]

  inputs --> code --> rules
  rules --> done --> entry
  rules --> stuck --> agent --> entry
  entry --> human --> endnode
```

## The required comparison

Same inputs, same scorer. `truth.json` is hidden from all three.

```mermaid
flowchart LR
  data["Transfers, invoices, policy"]
  data --> A["A. Rules only"]
  data --> B["B. Rules, then one agent on abstentions"]
  data --> C["C. One prompt. No tools."]
  A --> render["Same code writes the journal amount"]
  B --> render
  C --> render
  render --> score["Same scorer"]
```

A is the baseline. B is the system. C shows what happens when the model has the documents and no tools. Approach D, two agents, is not in this build.

## One payment the rules cannot finish

```mermaid
sequenceDiagram
  participant Rules
  participant Agent as One agent
  participant Tools as Tools in code
  participant Queue as SQLite queue
  participant You

  Rules->>Rules: Amount collides, or payee is ambiguous
  Rules->>Agent: This payment only
  Agent->>Tools: search_policy
  Tools-->>Agent: Clause text
  Agent->>Tools: draft_journal_entry
  Note over Tools: Tool computes the amount. The model does not.
  Tools->>Queue: One draft, bound to that amount and those accounts
  You->>Queue: Approve, reject, or send back a tampered draft
  Note over Queue: A crash retry must not create a second draft
```

The agent never sees raw PDF text. It sees tool output. A clear payment never reaches the agent.
