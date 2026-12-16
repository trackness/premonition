from app.auth.vault import Vault

OLD_KEY = "o" * 32
NEW_KEY = "n" * 32


def test_encrypted_text_decrypts():
    vault = Vault.from_secrets([NEW_KEY])
    token = vault.encrypt("an access token")
    assert token != b"an access token"
    assert vault.decrypt(token) == "an access token"
