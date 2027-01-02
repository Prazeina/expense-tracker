# Privacy and security

Run this app on a trusted computer for one local household. It does not provide
multi-user account isolation. Keep the server bound to localhost. Avoid public
hosting, port forwarding and shared machines.

## Private files

| Location | Contents |
| --- | --- |
| `statements/` or your configured folder | Original files and uploads, potentially including full account numbers |
| `data/` | Ledger, manual edits, account assignments, backups and settings |
| `app/personal_rules.json` | Merchant preferences and classification history |
| Your downloads and exports | Transaction descriptions and amounts |

New ledgers are unencrypted by default. Protect your device and backups.
Removing a file or a dashboard entry does not guarantee erasure of edits,
backups, exports or files in Trash. Demo mode uses a temporary directory that
may survive an abrupt shutdown.

For PDF layout suggestions, the tracker sends only recognized column labels,
account-type flags and masked examples of row structure to a local model.
The PDF and its transaction values are parsed in Python. Approved layouts
are kept in `data/pdf_layouts.json` by default as hashed identifiers and
format choices. They are private to the installation.

Other Ollama features can pass questions, merchant descriptions and financial context
to a local model process. Only enable them with a trusted local setup.
Use the demo to make screenshots. Review log messages and paths before sharing.

## Contributing and reporting

Keep real data out of issues, Git commits and pull requests. Git ignores many
local file types, but tracked files and force-added files can still be published.
Keep the two tracked CSV examples synthetic. Review the staged diff locally.

For a suspected security issue, contact the maintainer privately through the
repository's private reporting option if available. Include the version, platform
and a minimal synthetic example. Do not attach real statements, credentials,
database contents or personal rules.
