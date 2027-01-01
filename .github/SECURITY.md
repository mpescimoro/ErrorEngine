# Security

## Reporting a vulnerability

Please do not open a public issue. Report it privately on GitHub, with [Report a vulnerability](https://github.com/mpescimoro/ErrorEngine/security/advisories/new). Only you and the maintainer can read the report.

Write the version of ErrorEngine, how it is installed, the steps that show the problem, and what somebody could do with it. Use made-up data: the report does not need real passwords, addresses or rows.

You will get a first answer within a week. If the problem is confirmed, the fix comes with a new version and an advisory, which names you unless you prefer otherwise. Please keep the details private until then.

## Supported versions

Only the latest version gets security fixes. See [Updating](../docs/installation.md#updating).

## What is expected

ErrorEngine is intended for internal network use, and its single user can (as of today) do everything. This is known and expected:

- Whoever signs in can run any query that the database user allows, and can make ErrorEngine call addresses of the internal network.
- The check that refuses the statements that change data stops mistakes, not somebody who tries to get around it. Only a database user that can only read rules out every change, see [Statements that change data](../docs/configuration.md#statements-that-change-data).
- The rows of the errors are not encrypted in the database of ErrorEngine. Only passwords and tokens are.

[Security](../docs/configuration.md#security) lists how to protect an installation.
