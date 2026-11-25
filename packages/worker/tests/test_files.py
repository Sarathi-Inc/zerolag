"""File bytes at rest (ADR 0019 §1, §3, #244): encrypted per file, bound to their tenant
and ID; and only types the platform takes, checked by their bytes."""

import pytest

from agent_worker.encryption import InMemoryKeyService
from agent_worker.files import (
    FileRefused,
    FileVault,
    FileVaultError,
    check_content,
    file_key,
)
from agent_worker.payloads import InMemoryObjectStore

PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n% secret invoice INV-42\n%%EOF\n"


async def test_a_file_is_encrypted_at_rest_and_reads_back():
    store, keys = InMemoryObjectStore(), InMemoryKeyService()
    vault = FileVault(store, keys)
    digest = await vault.put("acme", "fil_1", PDF)
    stored = store.objects[file_key("acme", "fil_1")]
    assert b"INV-42" not in stored and stored.startswith(b"ABF1")
    assert await vault.get("acme", "fil_1") == PDF
    import hashlib

    assert digest == hashlib.sha256(PDF).hexdigest()


async def test_ciphertext_moved_to_another_file_or_tenant_doesnt_decrypt():
    store, keys = InMemoryObjectStore(), InMemoryKeyService()
    vault = FileVault(store, keys)
    await vault.put("acme", "fil_1", PDF)
    sealed = store.objects[file_key("acme", "fil_1")]
    store.objects[file_key("acme", "fil_2")] = sealed
    store.objects[file_key("globex", "fil_1")] = sealed
    for tenant, ident in (("acme", "fil_2"), ("globex", "fil_1")):
        with pytest.raises(FileVaultError, match="don't decrypt"):
            await vault.get(tenant, ident)
    tampered = bytearray(sealed)
    tampered[-1] ^= 1
    store.objects[file_key("acme", "fil_1")] = bytes(tampered)
    with pytest.raises(FileVaultError):
        await vault.get("acme", "fil_1")


async def test_a_store_with_keys_refuses_a_plain_file():
    store = InMemoryObjectStore()
    await FileVault(store).put("acme", "fil_1", PDF)  # a laptop without OpenBao
    assert await FileVault(store).get("acme", "fil_1") == PDF
    with pytest.raises(FileVaultError, match="isn't encrypted"):  # written around encryption
        await FileVault(store, InMemoryKeyService()).get("acme", "fil_1")


async def test_deleting_removes_the_bytes():
    store = InMemoryObjectStore()
    vault = FileVault(store, InMemoryKeyService())
    await vault.put("acme", "fil_1", PDF)
    await vault.delete("acme", "fil_1")
    assert file_key("acme", "fil_1") not in store.objects


@pytest.mark.parametrize(
    ("data", "media_type"),
    [
        (PDF, "application/pdf"),
        (b"\x89PNG\r\n\x1a\n....", "image/png"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        ("Résumé, plain text".encode(), "text/plain; charset=utf-8"),
        (b"a,b\n1,2\n", "text/csv"),
    ],
)
def test_types_it_takes_are_checked_by_their_bytes(data, media_type):
    assert check_content(data, media_type) == media_type.split(";")[0]


@pytest.mark.parametrize(
    ("data", "media_type", "why"),
    [
        (b"MZ\x90\x00 an executable", "application/pdf", "aren't application/pdf"),
        (PDF, "application/x-msdownload", "isn't a type"),
        (b"\xff\xfe\x00\x00", "text/plain", "not UTF-8"),
        (b"text\x00with a null", "text/html", "binary"),
        (b"%PDF-" + b"x" * 100, "application/pdf", "at most"),
    ],
)
def test_what_it_refuses(data, media_type, why):
    with pytest.raises(FileRefused, match=why):
        check_content(data, media_type, max_bytes=64)


async def test_knowledge_originals_are_encrypted_and_old_ones_still_read():
    """ADR 0019 §9: originals are sealed like files; those stored before #244 aren't, and
    read as they are, for knowledge only."""
    from agent_worker.files import seal, unseal

    keys = InMemoryKeyService()
    aad = b"agent-builder/knowledge/v1:tenants/acme/knowledge/s1/v1/original"
    sealed = await seal(PDF, keys, aad)
    assert b"INV-42" not in sealed and await unseal(sealed, keys, aad) == PDF
    with pytest.raises(FileVaultError):  # moved to another version: refused
        await unseal(sealed, keys, aad.replace(b"/v1/", b"/v2/"))
    assert await unseal(PDF, keys, aad, legacy_plain=True) == PDF  # from before #244
    with pytest.raises(FileVaultError):  # but never for files
        await unseal(PDF, keys, aad)
