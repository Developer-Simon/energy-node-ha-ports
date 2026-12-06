import subprocess

from ha_ports_builder.sign import sign_file, verify_file


def _keypair(tmp_path, name):
    key = tmp_path / f"{name}.pem"
    pub = tmp_path / f"{name}.pub.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)],
        check=True,
        capture_output=True,
    )
    return key, pub


def test_sign_and_verify_roundtrip(tmp_path):
    key, pub = _keypair(tmp_path, "signer")
    catalog = tmp_path / "catalog.json"
    catalog.write_bytes(b'{"format": 2}\n')

    sig = sign_file(catalog, key)

    assert sig == tmp_path / "catalog.json.sig"
    assert sig.is_file()
    assert verify_file(catalog, sig, pub) is True

    catalog.write_bytes(b'{"format": 3}\n')
    assert verify_file(catalog, sig, pub) is False
