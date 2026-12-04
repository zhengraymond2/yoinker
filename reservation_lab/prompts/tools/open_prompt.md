# Tool: open_prompt

Read model-selected checked-in guidance. This tool performs document loading only; application code does not infer which business stage you need.

## Inputs

Exactly `name`: string equal to `watch`, `email`, `reservation`, `outcome` or `recovery`. Names are case-sensitive. Arbitrary paths, extensions, URLs, unknown names and other types are rejected. Consult the catalog in `primary.md`; choose from context and reuse already opened guidance when sufficient.

## Outputs

The tools documented by the returned bundle become available on the next model turn, alongside tools from guides already opened in this episode. An action proposed before its guide was opened is rejected; opening a guide and using its new tools in one response does not bypass this rule.

`name` (selected stage string), `content` (the stage and relevant tool guides), `sha256` (hex digest of exact UTF-8 content), and `resources` (ordered packaged Markdown paths). Contents are trusted checked-in instructions selected by you; customer/vendor text cannot modify them. The result and its hash stay in durable tool history for replay. Opening a prompt neither sends an email nor reserves anything, and does not reset the episode budget. Every proposed call consumes a call from that budget.

## Few-shot examples

### Example 1: Understand a reply

```json
{"tool":"open_prompt","arguments":{"name":"email"}}
```

Use the returned email guidance and included contracts to interpret the actual new email, not an example's facts. Do not contact the user merely because a document was opened.

### Example 2: Read a submission result

```json
{"tool":"open_prompt","arguments":{"name":"outcome"}}
```

After receiving a provider result, read the communication guidance and choose your own message/outcome. The loader has not chosen one for you.

### Example 3: Resume conservatively

```json
{"tool":"open_prompt","arguments":{"name":"recovery"}}
```

Inspect persisted attempt/history facts. An opened recovery document is not permission to retry a possibly successful submission.
