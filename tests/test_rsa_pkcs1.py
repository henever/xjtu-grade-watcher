from __future__ import annotations

import base64
import unittest

from xjtu_grade_watcher.fetchers.rsa_pkcs1 import (
    parse_rsa_public_key_pem,
    rsa_encrypt_pkcs1v15_b64,
)

# Public key served by https://login.xjtu.edu.cn/cas/jwt/publicKey (public asymmetric key)
SAMPLE_RSA_PEM = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA2u2v/bjSIVsaxCBBxkjW
f7LpmsjuhFJUJE7MYTn9hBcDXlK4smgtNoMqmGz4ztg5t1h+h0fqrJT3WkdoLV/F
KC8OwElTe+p+YLqA6/PgmGtsffcQmAW0eye5NygiWM+B0tO69ML6jNLpAWAvXwod
5kr/k7qsM1DGTux+e7bjdFz/IA8vOZx3IlGHnX+RE/uBJUwPXHnLPw5pQSwkWwfp
PwxMrgzwik6htqRHF2c7Z+pJToXbrIJWD5nmRiU6jzgu8ncLqbMb3WNOKSodcEnl
UpTH/ApH56IOJHWpq3mxJL9DaUaWzjziR93wjlyvR1K4VM7TLqD35CVZQaoE5FWg
ZwIDAQAB
-----END PUBLIC KEY-----"""


class TestRsaPkcs1(unittest.TestCase):
    def test_parses_2048_bit_spki_pem_and_encrypts(self) -> None:
        n, e = parse_rsa_public_key_pem(SAMPLE_RSA_PEM)
        self.assertEqual(e, 65537)
        self.assertEqual(n.bit_length(), 2048)

        ct1 = rsa_encrypt_pkcs1v15_b64(SAMPLE_RSA_PEM, "test-password-123")
        ct2 = rsa_encrypt_pkcs1v15_b64(SAMPLE_RSA_PEM, "test-password-123")
        self.assertEqual(len(base64.b64decode(ct1)), 256)
        # Random PKCS#1 v1.5 padding ensures distinct ciphertexts
        self.assertNotEqual(ct1, ct2)


if __name__ == "__main__":
    unittest.main()
