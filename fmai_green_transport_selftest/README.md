# FMAI Green transport self-test

This manual, one-shot app generates a single synthetic event and signs it with a new local key. It has no sensor or Supervisor API access. The key is discarded after signing and the synthetic batch is retained in the app's own data directory for byte-identical retry.

Start with an empty origin to obtain the public key, producer ID, epoch and batch digest in the log. The verifier must pin that proof for a short window before sending. Configure the verifier's HTTPS origin and, if required, the access credentials issued for that origin. Start again to send the same synthetic batch. A passing response confirms the digest and explicitly carries no source acknowledgment. Credentials, private keys and sensor data are absent from the source tree.
