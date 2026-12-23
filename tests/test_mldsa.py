"""Tests for the isolated FIPS 204 ML DSA module and license_gate integration."""

import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from threskor import license_gate, mldsa  # noqa: E402


# Official NIST ACVP FIPS 204 keyGen known answer test vectors (seed to SHA256 of pk and sk).
ACVP_KEYGEN_KATS = (
    (
        "ML-DSA-44",
        "0B12FA1C4D28BC2EE27D7973AE400991B26C7D97497B4F4EEF66D2D945BDD22B",
        "a7c7d2055af14cf83f371b775bdc826a1f4c06ff753a141a9e99d15ddf27086b",
        "502286ec7f96bab99160a05371903f64c4d01eff35a2f45fb35c261c7560a029",
    ),
    (
        "ML-DSA-65",
        "89FA68C4FB91EF4B99881FEEC9C101B9B58387D20AC49067FCD0948EE63ABDF7",
        "2e1ce7bf4fa9e8fe95222ee73e72656b3fda0c15b5f0fc0f5906f4a20254c9e7",
        "62d32c82bfb6a82dd8f657c3436b52cdc3101fc93df813d15c3ae6fd35508ad8",
    ),
    (
        "ML-DSA-87",
        "8998D24AC3C5BC14F7A882DB264AD148BDA19CA0245B5FF3619C23886EAAE8E8",
        "50fd0cb1bdcec5db75098c5acfd140cd0cf09ebae89b761fab699e549b81f8ef",
        "5a4eab3182818d36036fdfc369f8019d136fc404e687f40f65169b5606132ff8",
    ),
)


class TestMLDSA(unittest.TestCase):
    def test_acvp_keygen_kats_all_variants(self):
        for variant, seed_hex, pk_sha256, sk_sha256 in ACVP_KEYGEN_KATS:
            with self.subTest(variant=variant):
                pk, sk = mldsa.keygen_internal(bytes.fromhex(seed_hex), variant=variant)
                self.assertEqual(hashlib.sha256(pk).hexdigest(), pk_sha256)
                self.assertEqual(hashlib.sha256(sk).hexdigest(), sk_sha256)

    def test_sign_and_verify_all_variants(self):
        for idx, variant in enumerate(("ML-DSA-44", "ML-DSA-65", "ML-DSA-87")):
            with self.subTest(variant=variant):
                seed = bytes([idx + 1]) * 32
                pk, sk = mldsa.keygen(variant=variant, seed=seed)
                msg = b"threskor commercial license test payload"
                ctx = b"threskor_license"
                sig = mldsa.sign(sk, msg, context=ctx, variant=variant, deterministic=True)
                self.assertTrue(mldsa.verify(pk, msg, sig, context=ctx, variant=variant))
                # Variant auto detection from public key length.
                self.assertTrue(mldsa.verify(pk, msg, sig, context=ctx))

    def test_rejects_tampered_signature_message_key_and_context(self):
        pk, sk = mldsa.keygen(variant="ML-DSA-65", seed=b"\x11" * 32)
        pk_other, _ = mldsa.keygen(variant="ML-DSA-65", seed=b"\x22" * 32)
        msg = b"license:macrodark:test"
        ctx = b"ctx1"
        sig = mldsa.sign(sk, msg, context=ctx, variant="ML-DSA-65", deterministic=True)
        self.assertTrue(mldsa.verify(pk, msg, sig, context=ctx, variant="ML-DSA-65"))

        # Modified message.
        self.assertFalse(mldsa.verify(pk, msg + b"!", sig, context=ctx, variant="ML-DSA-65"))
        # Modified context.
        self.assertFalse(mldsa.verify(pk, msg, sig, context=b"ctx2", variant="ML-DSA-65"))
        # Wrong public key.
        self.assertFalse(mldsa.verify(pk_other, msg, sig, context=ctx, variant="ML-DSA-65"))
        # Flipped bit in c_tilde.
        bad_c = bytearray(sig)
        bad_c[0] ^= 0x01
        self.assertFalse(mldsa.verify(pk, msg, bytes(bad_c), context=ctx, variant="ML-DSA-65"))
        # Flipped bit in z.
        bad_z = bytearray(sig)
        bad_z[100] ^= 0x80
        self.assertFalse(mldsa.verify(pk, msg, bytes(bad_z), context=ctx, variant="ML-DSA-65"))
        # Truncated and oversized signatures.
        self.assertFalse(mldsa.verify(pk, msg, sig[:-1], context=ctx, variant="ML-DSA-65"))
        self.assertFalse(mldsa.verify(pk, msg, sig + b"\x00", context=ctx, variant="ML-DSA-65"))
        # Context exceeding 255 bytes.
        self.assertFalse(mldsa.verify(pk, msg, sig, context=b"a" * 256, variant="ML-DSA-65"))


class TestLicenseGateMLDSA(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.prev_home = os.environ.get("THRESKOR_HOME")
        os.environ["THRESKOR_HOME"] = self.home
        self.pk, self.sk = mldsa.keygen(variant="ML-DSA-65", seed=b"\x33" * 32)
        self.pk_b64 = base64.b64encode(self.pk).decode("ascii")

    def tearDown(self):
        if self.prev_home is None:
            os.environ.pop("THRESKOR_HOME", None)
        else:
            os.environ["THRESKOR_HOME"] = self.prev_home
        self.tmp.cleanup()

    def _write_license(self, payload: bytes, signature: bytes, context: bytes | None = None) -> str:
        path = os.path.join(self.tmp.name, "commercial_license.json")
        doc = {
            "payload": base64.b64encode(payload).decode("ascii"),
            "signature": base64.b64encode(signature).decode("ascii"),
        }
        if context is not None:
            doc["context"] = base64.b64encode(context).decode("ascii")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        return path

    def test_empty_owner_key_still_rejects_even_signed_license(self):
        self.assertEqual(license_gate.LICENSE_PUBLIC_KEY_PEM, "")
        self.assertEqual(license_gate.LICENSE_PUBLIC_KEY_MLDSA_B64, "")
        payload = b'{"licensee":"acme","tier":"commercial"}'
        sig = mldsa.sign(self.sk, payload, variant="ML-DSA-65", deterministic=True)
        lic_path = self._write_license(payload, sig)
        decision = license_gate.evaluate(
            {"offering_mode": "service_to_others", "commercial_license_path": lic_path}
        )
        self.assertFalse(decision["allowed"])
        self.assertTrue(license_gate.evaluate({"offering_mode": "own_use"})["allowed"])

    def test_configured_mldsa_key_accepts_valid_and_rejects_tampered(self):
        payload = b'{"licensee":"acme","tier":"commercial"}'
        sig = mldsa.sign(self.sk, payload, variant="ML-DSA-65", deterministic=True)
        lic_path = self._write_license(payload, sig)

        with mock.patch.object(license_gate, "LICENSE_PUBLIC_KEY_MLDSA_B64", self.pk_b64):
            valid = license_gate.evaluate(
                {"offering_mode": "service_to_others", "commercial_license_path": lic_path}
            )
            self.assertTrue(valid["allowed"])

            # Tampered payload must be rejected.
            tampered_path = self._write_license(payload + b" ", sig)
            tampered = license_gate.evaluate(
                {"offering_mode": "service_to_others", "commercial_license_path": tampered_path}
            )
            self.assertFalse(tampered["allowed"])

            # Tampered signature must be rejected.
            bad_sig = bytearray(sig)
            bad_sig[10] ^= 0xFF
            bad_sig_path = self._write_license(payload, bytes(bad_sig))
            rejected = license_gate.evaluate(
                {"offering_mode": "service_to_others", "commercial_license_path": bad_sig_path}
            )
            self.assertFalse(rejected["allowed"])

        # Wrong public key must be rejected.
        wrong_pk, _ = mldsa.keygen(variant="ML-DSA-65", seed=b"\x44" * 32)
        wrong_b64 = base64.b64encode(wrong_pk).decode("ascii")
        with mock.patch.object(license_gate, "LICENSE_PUBLIC_KEY_MLDSA_B64", wrong_b64):
            wrong = license_gate.evaluate(
                {"offering_mode": "service_to_others", "commercial_license_path": lic_path}
            )
            self.assertFalse(wrong["allowed"])

    def test_mldsa_failure_is_isolated_and_never_blocks_personal_use(self):
        payload = b'{"licensee":"acme"}'
        sig = mldsa.sign(self.sk, payload, variant="ML-DSA-65", deterministic=True)
        lic_path = self._write_license(payload, sig)

        with (
            mock.patch.object(license_gate, "LICENSE_PUBLIC_KEY_MLDSA_B64", self.pk_b64),
            mock.patch.object(mldsa, "verify", side_effect=RuntimeError("simulated module error")),
        ):
            own = license_gate.evaluate({"offering_mode": "own_use"})
            self.assertTrue(own["allowed"])
            svc = license_gate.evaluate(
                {"offering_mode": "service_to_others", "commercial_license_path": lic_path}
            )
            self.assertFalse(svc["allowed"])


if __name__ == "__main__":
    unittest.main()
