"""Signed approvals: an Ed25519 key, encrypted with a passphrase that only the user knows.

The private key lives in the user's home folder, outside the project. The server needs only the public key.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import TYPE_CHECKING

from .store import DriverError, Store, canonical

if TYPE_CHECKING:
    from .models import Approval


def key_path(project_id: str) -> Path:
    base = os.environ.get("DSP_SPEC_KEY_DIR")
    return (Path(base) if base else Path.home() / ".dsp-spec-driver" / "keys") / f"{project_id}.pem"


def create_key(store: Store, passphrase: str) -> None:
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if len(passphrase) < 8:
        raise DriverError("The passphrase needs at least 8 characters.")
    private = Ed25519PrivateKey.generate()
    pem = private.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.BestAvailableEncryption(passphrase.encode()))
    path = key_path(store.setting("project_id"))
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(pem)
    public = private.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
    store.set_setting("public_key", base64.b64encode(public).decode())


def fingerprint(store: Store) -> str:
    import hashlib

    return hashlib.sha256(store.setting("public_key").encode()).hexdigest()[:16]


def _message(store: Store, approval: Approval) -> bytes:
    data = approval.model_dump(mode="json", exclude={"signature"})
    return canonical([store.setting("project_id"), data]).encode()


def sign(store: Store, approval: Approval, passphrase: str) -> Approval:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    path = key_path(store.setting("project_id"))
    if not path.is_file():
        raise DriverError(f"Signing key not found: {path}. It exists only on the computer where the project was created.")
    try:
        key = load_pem_private_key(path.read_bytes(), passphrase.encode())
    except ValueError as error:
        raise DriverError("Wrong passphrase.") from error
    assert isinstance(key, Ed25519PrivateKey)
    return approval.model_copy(update={"signature": base64.b64encode(key.sign(_message(store, approval))).decode()})


def signature_is_valid(store: Store, approval: Approval) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(store.setting("public_key")))
        key.verify(base64.b64decode(approval.signature or ""), _message(store, approval))
    except (InvalidSignature, ValueError):
        return False
    return True
