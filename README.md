# FMAI isolated self-tests

Supervisor repository for the **FMAI journaltest** add-on. It uses synthetic fixtures in its own data volume and runs on manual start. It has no device access, host mount, broker connection, Supervisor API access or remote ingestion. The production collector is not distributed here.

## Releases and recovery

Version 0.2.0 supports ARM64 and AMD64. Supervisor builds the image from the release recipe on the target architecture. No external container pipeline is required. The manifest verifies the fixture bytes before execution. The app prints a certificate with the architecture, bundle digest, elapsed time, CPU, peak RSS and disk before and after.

Tag the exact reviewed source for each release. Keep old tags immutable. If the previous release needs restoring, use an add-on-only backup containing its image and data, or re-release the previous reviewed source under a new version. This procedure applies only to the synthetic test add-on.

## Source package provenance

Follow the [Green app release policy](AGENTS.md) before each install or update. For an app with a self-contained source directory, `config.json`, and `Dockerfile`, build its source bundle with Git and Python 3.11 or newer.

```sh
python3 scripts/package_app.py fmai_green_transport_selftest --ref <reviewed-github-commit> --out <existing-artifact-directory>
```

The command creates a directory for the app version containing the source archive and `provenance.json`. It reads the exact commit, excludes workspace edits and untracked files, and refuses to overwrite a previous output. Verify the recorded commit on GitHub and the archive's SHA-256 before installing. Keep the provenance file with the installation record.
