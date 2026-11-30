# Routing Rules

Send each error to different recipients depending on its content.

## Example

```
If WAREHOUSE contains "EU"   →  warehouse-eu@company.com
If PRIORITY equals "HIGH"    →  urgent@company.com, manager@company.com
No rule matches              →  support@company.com
```

## Setup

Routing is in the query form (**Edit**), in **Conditional routing**: it appears after the query has been saved once.

1. Turn on **Conditional routing**
2. Set the **Default recipients**, what happens **When no rule matches** (send to the default recipients, or don't send) and the **Emails**: one per recipient, with all their errors, or one per error
3. **Add rule**: name, recipients, logic (all conditions or at least one), priority
4. Add the conditions: field (a column of the query), operator, value; **Aa** makes the comparison case-sensitive
5. **Save rule**

A rule can be paused by unticking **Rule active**. **Stop on match** skips the rules after it.

## How rules are applied

- Rules are checked by priority, lowest number first
- Every rule that matches adds its recipients, until a rule with **Stop on match**
- A rule without conditions always matches
- With routing on, errors no longer go to the query's **Recipients**: each one goes to the recipients of the rules it matches, and one that matches no rule goes to the default recipients, or to nobody
- Routing applies to email only: notification channels receive every error
- Reminders follow the latest row of the error: with a rule on a field that changes, a status for example, they go to the recipients the row matches now

## Operators

| Operator | Matches when the field |
|----------|------------------------|
| `equals` | is equal to the value |
| `not_equals` | is different from the value |
| `contains` | contains the value |
| `not_contains` | does not contain the value |
| `startswith` | starts with the value |
| `endswith` | ends with the value |
| `in` | is one of the comma-separated values |
| `not_in` | is none of the comma-separated values |
| `gt` | is greater than the number |
| `gte` | is greater than or equal to the number |
| `lt` | is less than the number |
| `lte` | is less than or equal to the number |
| `is_empty` | is empty or missing |
| `is_not_empty` | has a value |
| `regex` | matches the regular expression |

The field is compared as text, as every database gives it: a number in one form (`12.000` is `12`, `1.500` is `1.5`), a date in ISO 8601 (`2026-11-27T10:00:00`). The number operators read the value as a number.
