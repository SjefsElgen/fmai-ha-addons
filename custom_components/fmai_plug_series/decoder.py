"""Read-only decoder of committed v2 publications. No journal or ACK writes."""
import base64
import hashlib
import json
import re
import zlib
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

NAMES = frozenset(f"SP{i:02d}" for i in range(1, 11) if i != 3)
BASIC = ("power", "current", "voltage")
ENERGY = ("energy", "energy_today", "energy_month", "energy_yesterday")
TOPIC = "zigbee2mqtt/fmai/plug-series"
LIMIT = 65536


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class Decoder:
    def __init__(self, registration, pins):
        if set(pins) != NAMES or len(set(pins.values())) != len(NAMES) or not all(
            re.fullmatch("[a-f0-9]{16}", value) for value in pins.values()
        ):
            raise ValueError("invalid source scope")
        self.pins = dict(pins)
        self.stream = registration["producer"], registration["epoch"]
        jwk = registration["public_key"]
        if "d" in jwk or jwk["crv"] != "Ed25519" or jwk["kty"] != "OKP":
            raise ValueError("invalid registration")
        self.verifier = Ed25519PublicKey.from_public_bytes(
            base64.urlsafe_b64decode(jwk["x"] + "=")
        )

    def unpack(self, payload):
        if len(payload) > 90000:
            raise ValueError("packet size")
        obj = json.loads(payload)
        if not isinstance(obj, dict) or set(obj) != {"__fmai_series"}:
            raise ValueError("packet shape")
        z = zlib.decompressobj(-15)
        body = z.decompress(base64.b64decode(obj["__fmai_series"], validate=True), LIMIT+1)
        if not z.eof or z.unused_data or not body or len(body)>LIMIT or body.count(b"\n")>=48:
            raise ValueError("invalid stream boundary")
        records = []
        prev = 0
        for raw in body.split(b"\n"):
            if len(raw)>8192:
                raise ValueError("record size")
            obj = json.loads(raw)
            marker = obj.pop("__fmai_journal")
            m = marker["meta"]
            name = m["topic"].removeprefix("zigbee2mqtt/")
            if (m["protocol"] != "fmai-producer-journal-v2" or
                (m["producer"], m["epoch"]) != self.stream or name not in self.pins or
                m["topic"] != "zigbee2mqtt/"+name or
                m["source"] != {"kind":"device","id":self.pins[name]} or
                m["basis"] != "publication" or m["empty"] is not False or
                m["qos"] != 0 or m["retain"] is not False or m["properties"] is not None or
                not re.fullmatch("[1-9][0-9]{0,18}",m["sequence"])):
                raise ValueError("publication scope")
            seq = int(m["sequence"])
            if seq <= prev:
                raise ValueError("publication order")
            prev = seq
            prefix = b'{"__fmai_journal":'+canonical(marker)+b','
            original = b'{'+raw[len(prefix):]
            if (not raw.startswith(prefix) or len(original)!=m["input_size"] or
                hashlib.sha256(original).hexdigest()!=m["input_sha256"]):
                raise ValueError("publication checksum")
            self.verifier.verify(base64.b64decode(marker["signature"],validate=True),canonical(m))
            at = datetime.fromisoformat(m["at"]).timestamp()
            records.append((seq, name, at, obj))
        return records
