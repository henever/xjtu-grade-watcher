"""Pure-Python RSA PKCS#1 v1.5 encryption (JSEncrypt-compatible) with zero C dependencies."""

from __future__ import annotations

import base64
import secrets


def _read_der_length(data: bytes, offset: int) -> tuple[int, int]:
    first = data[offset]
    offset += 1
    if first < 0x80:
        return first, offset
    num_bytes = first & 0x7F
    if num_bytes == 0 or offset + num_bytes > len(data):
        raise ValueError("Invalid DER length encoding")
    length = int.from_bytes(data[offset : offset + num_bytes], "big")
    return length, offset + num_bytes


def _read_der_element(data: bytes, offset: int, expected_tag: int) -> tuple[bytes, int]:
    if offset >= len(data) or data[offset] != expected_tag:
        raise ValueError(f"Expected DER tag 0x{expected_tag:02x} at offset {offset}")
    length, body_start = _read_der_length(data, offset + 1)
    body_end = body_start + length
    if body_end > len(data):
        raise ValueError("Truncated DER element")
    return data[body_start:body_end], body_end


def parse_rsa_public_key_pem(pem_text: str) -> tuple[int, int]:
    """Parse a SubjectPublicKeyInfo (`BEGIN PUBLIC KEY`) PEM into `(n, e)`."""
    lines = [
        line.strip()
        for line in pem_text.strip().splitlines()
        if line.strip() and not line.strip().startswith("-----")
    ]
    der = base64.b64decode("".join(lines))

    # SubjectPublicKeyInfo ::= SEQUENCE { algorithm AlgorithmIdentifier, subjectPublicKey BIT STRING }
    spki_body, _ = _read_der_element(der, 0, 0x30)
    _, pos = _read_der_element(spki_body, 0, 0x30)  # skip AlgorithmIdentifier
    bit_string, _ = _read_der_element(spki_body, pos, 0x03)
    if not bit_string or bit_string[0] != 0:
        raise ValueError("Unexpected BIT STRING unused bits in RSA public key")

    # RSAPublicKey ::= SEQUENCE { modulus INTEGER, publicExponent INTEGER }
    rsa_seq, _ = _read_der_element(bit_string[1:], 0, 0x30)
    n_bytes, pos2 = _read_der_element(rsa_seq, 0, 0x02)
    e_bytes, _ = _read_der_element(rsa_seq, pos2, 0x02)
    return int.from_bytes(n_bytes, "big"), int.from_bytes(e_bytes, "big")


def rsa_encrypt_pkcs1v15_b64(pem_text: str, plaintext: str) -> str:
    """Encrypt UTF-8 plaintext with RSAES-PKCS1-v1_5 and return Base64 string (matches JSEncrypt)."""
    n, e = parse_rsa_public_key_pem(pem_text)
    k = (n.bit_length() + 7) // 8
    msg = plaintext.encode("utf-8")
    if len(msg) > k - 11:
        raise ValueError("Plaintext too long for RSA PKCS#1 v1.5 key size")

    pad_len = k - len(msg) - 3
    padding = bytearray()
    while len(padding) < pad_len:
        byte = secrets.randbelow(255) + 1  # strictly non-zero per RFC 8017 section 7.2.1
        padding.append(byte)

    em = b"\x00\x02" + bytes(padding) + b"\x00" + msg
    m = int.from_bytes(em, "big")
    c = pow(m, e, n)
    return base64.b64encode(c.to_bytes(k, "big")).decode("ascii")
