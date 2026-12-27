from pathlib import Path
import shutil
import subprocess

from reelfactory import gemini, hosted_script, local_llm, settings, social, stock


def test_reading_settings_preserves_order_aliases_quotes_and_clears(tmp_path, monkeypatch):
    for name in ("GEMINI_API_KEY", "LOCAL_LLM_API_KEY", "INCEPTION_API_KEY", "POSTIZ_BASE_URL", "PEXELS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for module in (gemini, local_llm, stock):
        monkeypatch.setattr(module, "ROOT", tmp_path)
    (tmp_path / ".env").write_text(
        "# comment\ninvalid\n'GEMINI_KEY' = ''\nGOOGLE_API_KEY = 'first=key'\nGEMINI_KEY=later\n"
        "LOCAL_API_KEY=local\nINCEPTION_API_KEY=hosted\nPEXELS_KEY=pexels\n"
        "POSTIZ_BASE_URL=old\npostiz_BASE_URL=\"\"\n", encoding="utf-8-sig")
    assert gemini.resolve_key() == "first=key"
    assert local_llm.resolve_key() == "local"
    assert hosted_script.resolve_key("inception") == "hosted"
    assert stock.resolve_key("pexels") == "pexels"
    assert social.setting(tmp_path, "POSTIZ_BASE_URL", "fallback") == ""
    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    assert gemini.resolve_key() == "env-key"
    assert gemini.resolve_key("override") == "override"
    monkeypatch.setenv("POSTIZ_BASE_URL", " environment ")
    assert social.setting(tmp_path, "POSTIZ_BASE_URL") == "environment"
    assert settings.dotenv_value({"missing"}, tmp_path / "absent") is None


def test_checkout_keeps_private_brand_out_of_the_index(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    def git(directory, *args):
        return subprocess.check_output(["git", "-C", str(directory), *args], text=True).splitlines()
    assert git(repo, "ls-files", "--", "brand.yaml", "brand.example.yaml") == ["brand.example.yaml"]
    # Fresh checkouts have no client file. Exercise its on-disk lifecycle with a synthetic brand.
    git(tmp_path, "init", "--quiet")
    shutil.copyfile(repo / ".gitignore", tmp_path / ".gitignore")
    brand = tmp_path / "brand.yaml"
    brand.write_bytes(b"name: Example\n")
    (tmp_path / "brand.example.yaml").touch()
    git(tmp_path, "add", ".")
    assert git(tmp_path, "ls-files", "--", "brand.yaml", "brand.example.yaml") == ["brand.example.yaml"]
    assert brand.read_bytes() == b"name: Example\n"
