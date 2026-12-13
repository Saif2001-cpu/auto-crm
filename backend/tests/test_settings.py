from app import settings


def test_repository_env_and_explicit_database_overrides(tmp_path, monkeypatch):
    config = tmp_path / ".env"
    config.write_text("MONGODB_URI=mongodb://file.example.test/file_db\nMONGODB_DATABASE=env_db\n")
    monkeypatch.setattr(settings, "ROOT_ENV", config)
    for name in ("MONGO_URI", "MONGODB_URI", "MONGO_DATABASE", "MONGODB_DATABASE"):
        monkeypatch.delenv(name, raising=False)

    assert settings.database_settings() == ("mongodb://file.example.test/file_db", "env_db")
    monkeypatch.setenv("MONGO_URI", "mongodb://process.example.test")
    monkeypatch.setenv("MONGO_DATABASE", "process_db")
    assert settings.database_settings() == ("mongodb://process.example.test", "process_db")
    assert settings.database_settings("mongodb://test.example.test", "test_db") == (
        "mongodb://test.example.test", "test_db",
    )


def test_production_needs_explicit_database(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(settings, "ROOT_ENV", tmp_path / "absent.env")
    monkeypatch.setenv("FIELDWORK_ENV", "production")
    for name in ("MONGODB_URI", "MONGO_URI"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="MongoDB URI"):
        settings.database_settings()
    assert settings.database_settings("mongodb://configured.example.test")[0] == "mongodb://configured.example.test"


def test_production_requires_sign_in_configuration(tmp_path, monkeypatch):
    import pytest

    from app.main import create_app

    monkeypatch.setattr(settings, "ROOT_ENV", tmp_path / "absent.env")
    monkeypatch.setenv("FIELDWORK_ENV", "production")
    for name in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "FIELDWORK_WEB_ORIGIN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="OIDC"):
        create_app("mongodb://configured.example.test")
