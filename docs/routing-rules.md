# Routing rules

Routing rules send each error to different recipients and channels, depending on what the error contains:

```
If WAREHOUSE contains "EU"   →  warehouse-eu@company.com
If PRIORITY equals "HIGH"    →  urgent@company.com, manager@company.com, the Slack channel #incidents
No rule matches              →  support@company.com, the Teams channel of the support team
```

## Setup

The rules are in the query form, under **Conditional routing**. This part appears after you save the query for the first time.

1. Turn on **Conditional routing**.
2. Choose the **Default recipients** and the **Default channels**, and what happens **When no rule matches**: the error goes to them, or to nobody.
3. Choose the **Emails**: one for each recipient, with all their errors, or one for each error.
4. Click **Add rule** and give it a name, its recipients, its channels, or both.
5. Add the conditions. Each one has a column of the query, an operator and a value. **Aa** makes the comparison case-sensitive.
6. Choose whether all the conditions must match or just one of them, and the priority of the rule. Then click **Save rule**.

Untick **Rule active** to pause a rule.

## How rules are applied

- Rules are checked in order of priority, from the lowest number.
- Every rule that matches adds its recipients and its channels. After a rule with **Stop on match**, the others are not checked.
- A rule without conditions always matches.
- With routing on, the **Recipients** of the query are not used any more. An error that matches no rule goes to the default recipients and channels, or to nobody.
- A channel that is in no rule, and is not a default channel, gets no errors. The form points it out.
- Reminders follow the latest values of the error. If a rule looks at a column that changes, such as a status, they go to the recipients that match now.

## Test the rules

**Test the rules**, under the rules, shows where an error would go: the rules it matches, its recipients and its channels. Type some values, or click **Active errors** to use those of the query. The test uses the rules as saved.

## Operators

| Operator | Matches when the column |
|----------|-------------------------|
| `equals` | is equal to the value |
| `not_equals` | is different from the value |
| `contains` | contains the value |
| `not_contains` | does not contain the value |
| `startswith` | starts with the value |
| `endswith` | ends with the value |
| `in` | is one of the values, separated by commas |
| `not_in` | is none of the values, separated by commas |
| `gt` | is greater than the number |
| `gte` | is greater than the number, or equal |
| `lt` | is less than the number |
| `lte` | is less than the number, or equal |
| `is_empty` | is empty or missing |
| `is_not_empty` | has a value |
| `regex` | matches the regular expression |

The first eight operators and `regex` compare texts. They see a number in its shortest form (`12.000` is `12`) and a date in ISO 8601 (`2026-11-27T10:00:00`).
