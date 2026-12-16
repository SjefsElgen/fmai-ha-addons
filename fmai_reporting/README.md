# FMAI reporting

Standalone MQTT client to isolate radio control from the original journal and its ACK and storage. No HA state subscription, inbound commands or host mounts. Requires the Green journal v2 publication metadata, last_seen with timezone, Zigbee2MQTT 2.14.3 and Supervisor MQTT service. Only a matching live read of measuredValue, ZCL int16 for temperature or uint16 for humidity, enables configure. Units are seconds and hundredths. A device publication proves contact, unchanged composite values do not prove attribute reports.

Use Python 3.11+ and Git from the repository root. Run the tests and create the release from the reviewed GitHub SHA.

```
(cd fmai_reporting && python3 -B -m unittest)
python3 scripts/package_app.py fmai_reporting --ref "$SHA" --out /tmp
sha256sum /tmp/fmai_reporting-*/fmai_reporting-*.tar.gz
```

Check provenance.json against that SHA and the Supervisor repository before installation. Supervisor builds Dockerfile. The first release defaults to one pilot per model. Compare readbacks, attempts and wire time in the app log before enabling all. Observe disables commands. Stop and disable auto start for rollback, retaining /data/status.db. Never stop the broker or the journal. Only FMAI should consume the private retained status and acknowledge archived revisions. Restrict broker access to trusted clients.

Version 0.1.3 requires recent channel-specific readback, including after a delayed retry. In all mode only one pending repair per model, firmware and metric can proceed within a six-hour check window. A missing ACK does not release peers. Reads remain independent. MQTT delivery errors are not evidence of unsupported ZCL. Use Supervisor logs for radio latency, repair timestamps and local backlog. To roll back, stop this app and restore the verified predecessor with its existing volume. All 0.1 releases share the same database schema.
