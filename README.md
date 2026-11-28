# FMAI isolated self-tests

Supervisor repository for the **FMAI journaltest** add-on. It uses synthetic fixtures in its own data volume and runs on manual start. It has no device access, host mount, broker connection, Supervisor API access or remote ingestion. The production collector is not distributed here.

## Releases and recovery

Version 0.2.0 supports ARM64 and AMD64. Supervisor builds the image from the release recipe on the target architecture. No external container pipeline is required. The manifest verifies the fixture bytes before execution. The app prints a certificate with the architecture, bundle digest, elapsed time, CPU, peak RSS and disk before and after.

Tag the exact reviewed source for each release. Keep old tags immutable. If the previous release needs restoring, use an add-on-only backup containing its image and data, or re-release the previous reviewed source under a new version. This procedure applies only to the synthetic test add-on.
