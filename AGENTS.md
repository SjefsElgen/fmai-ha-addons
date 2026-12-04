# Custom Home Assistant Green apps

These rules apply to every new install, update, and rollback of a custom Green app. Use this repository for app sources where it fits. When an app belongs in another GitHub repository, use the same requirements there.

## Source and versions

- Commit and publish the complete buildable source to an authorized GitHub repository before installing it. The release commit must include the app configuration and options schema, source files and required build assets, dependency versions or locks, and reproducible build instructions. Reference any dependency outside the tree by an immutable revision, version, or digest.
- Give each changed release a new app version in its Supervisor configuration. A rollback may reuse an already published, verified artifact for the exact previous version. Once a version is prepared for installation, keep its source commit and artifact immutable. Record source for every constituent app file, including private overlay changes.
- Keep secrets, credentials, tokens, private runtime options, journal databases, and production data out of Git, build contexts, and release artifacts. Commit defaults and schemas. Supply private values through the app's runtime configuration.
- Do not use a running production app, local uncommitted files, or a checksum exception as a build source. Capture needed existing source through authorized read-only access, review it, and publish the complete reviewed source before releasing a replacement.

## Install and recovery provenance

- The supervisor is responsible for enforcing this policy. Build the source package from the exact GitHub commit and record the repository, commit SHA, app slug, app version, artifact name, and SHA-256. Verify the exact source revision and artifact digest before sending it to Supervisor. Retain the manifest with the release or installation record and confirm the installed version in Supervisor.
- Document the build command and prerequisites so a later operator can recreate the package from the recorded commit. Use the existing app-specific build when needed and record that artifact's own checksum. For self-contained JSON-configured apps in this repository, use `scripts/package_app.py` as documented in the README.
- Reuse the existing app slug and data volume for a compatible upgrade. Keep the reviewed predecessor source and document the supported rollback path. A source rollback must account for data compatibility and preserve the active journal.
- Leave currently installed historical versions alone unless a replacement is needed. Apply this policy before the next install or update.
