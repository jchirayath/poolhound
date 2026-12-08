# Standard exceptions

| Rule | Where | Reason | Owner | Expires |
|---|---|---|---|---|
| SUP-1 | deploy/requirements.in, deploy/requirements-gate.in and their locks | Owner asked on 2026-12-08 to take Dependabot's bumps before the 7-day release cooldown: boto3 1.44.19, cryptography 51.0.1, idna 3.21 (published 2026-12-04) and playwright 1.65.3 (2026-12-01; bundles a cross-spawn security fix in its driver). None carries an OSV advisory; osv-scanner must still come back clean on both locks, and every distribution is hash-pinned. | Jacob Chirayath | 2026-12-11 |
