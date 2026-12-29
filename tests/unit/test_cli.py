"""The command, the example company, the schemas and the starters."""

import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import DELETE, ENV, VALID
from jsonschema import Draft202012Validator

from mela_company_desk import __version__, cli
from mela_company_desk.cli import main
from mela_company_desk.config.env import references
from mela_company_desk.config.init import STARTERS, available
from mela_company_desk.config.schema import schemas
from mela_company_desk.providers import ProviderError

ROOT = Path(__file__).parents[2]
EXAMPLE = ROOT / "config.example"


@pytest.fixture(autouse=True)
def no_variables(monkeypatch):
    for line in (ROOT / ".env.example").read_text().splitlines():
        if re.match(r"[A-Z_]+=", line):
            monkeypatch.delenv(line.split("=")[0], raising=False)
    monkeypatch.delenv("MELA_CONFIG_DIR", raising=False)


def schema_for(name):
    folder, _, _ = name.rpartition("/")
    stem = folder.removesuffix("s") if folder else name.removesuffix(".yaml")
    return Draft202012Validator(json.loads(schemas()[f"{stem}.schema.json"]))


# -- check --------------------------------------------------------------------


def test_the_example_is_valid_offline(capsys):
    assert main(["config", "check", "--dir", str(EXAMPLE), "--offline"]) == 0
    out, err = capsys.readouterr()
    assert "valid (2 of 4 connectors enabled" in out
    assert "error" not in err


def test_the_example_needs_its_variables_otherwise(capsys):
    assert main(["config", "check", "--dir", str(EXAMPLE)]) == 1
    assert "LOCAL_LLM_KEY is not set" in capsys.readouterr().err


def test_check_looks_at_every_enabled_source(folder, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_check_models", lambda config: None)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("MELA_CONFIG_DIR", str(folder.root))
    folder.set("connectors/sdi.yaml", "path", "data/inbox")
    folder.set("connectors/crm.yaml", "base_url", "http://127.0.0.1:1")
    monkeypatch.setenv("ERP_URL", "postgresql://u:hunter2@127.0.0.1:1/db")
    folder.write("data/c1.csv", "id,co,name\n1,2,x\n")
    assert main(["config", "check"]) == 1
    out, err = capsys.readouterr()
    assert "connectors/exports.yaml: contacts: 1 file\n" in out
    assert "connectors/sdi.yaml: the folder data/inbox does not exist" in err
    assert "connectors/erp.yaml: cannot connect (" in err and "hunter2" not in err
    assert "connectors/crm.yaml: 127.0.0.1 cannot be reached (ConnectError)" in err

    folder.set("connectors/erp.yaml", "enabled", False)
    folder.set("connectors/crm.yaml", "enabled", False)
    folder.write("data/inbox/a.xml", "<x/>")
    assert main(["config", "check"]) == 0
    folder.write("data/c1.csv", "id,co\n1,2\n")
    assert main(["config", "check"]) == 1
    assert 'c1.csv has no column "name"' in capsys.readouterr().err


def test_a_model_that_is_not_there_is_only_a_warning(folder, monkeypatch, capsys):
    def provider(llm, name):
        if name == "claude":
            raise ProviderError("unset", "no key")
        return SimpleNamespace(missing=lambda: None)
    monkeypatch.setattr(cli, "provider", provider)
    cli._check_models(folder.check()[0])
    out, err = capsys.readouterr()
    assert "providers.local: m is there" in out
    assert "warning: llm.yaml: providers.claude: no key" in err


def test_ask_without_llm_yaml_says_why(folder, capsys):
    (folder.root / "llm.yaml").unlink()
    folder.set("schedules.yaml", "briefing", "provider", DELETE)
    assert main(["ask", "q", "--dir", str(folder.root)]) == 1
    assert "no llm.yaml, so there is no model to ask" in capsys.readouterr().err
    cli._check_models(folder.check()[0])
    assert "everything but `ask` works" in capsys.readouterr().out


@pytest.mark.parametrize(("args", "message"), [
    (["ask", " "], "empty"),
    (["ask", "q", "--provider", "lcal"], 'did you mean "local"?'),
    (["ask", "q", "--as", "nobody"], 'no role "nobody"'),
    (["ask", "q", "--lang", "en"], "should be one of: it"),
    (["eval", "--cases", "nowhere.json"], "nowhere.json"),
])
def test_ask_and_eval_refuse_wrong_usage(folder, args, message, capsys):
    assert main([*args, "--dir", str(folder.root)]) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(("args", "code", "message"), [
    (["exprts"], 2, 'did you mean "exports"?'),
    (["exports"], 1, "`enabled: false`"),
    (["erp"], 1, "ERP_URL is not set"),
])
def test_sync_refuses_before_it_needs_the_database(folder, args, code, message, capsys):
    folder.set("connectors/exports.yaml", "enabled", False)
    assert main(["sync", "--dir", str(folder.root), *args]) == code
    err = capsys.readouterr().err
    assert message in err and "LLM_KEY" not in err


@pytest.mark.parametrize("args", [[], ["erp", "--all"]])
def test_sync_wrong_usage(args):
    with pytest.raises(SystemExit) as e:
        main(["sync", *args])
    assert e.value.code == 2


def test_a_broken_folder_exits_1(tmp_path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "c")
    path = tmp_path / "c" / "company.yaml"
    path.write_text(path.read_text().replace("currency:", "curency:"))
    assert main(["config", "check", "--dir", str(tmp_path / "c"), "--offline"]) == 1
    err = capsys.readouterr().err
    assert 'company.yaml: curency: unknown key; did you mean "currency"?' in err
    assert "2 errors" in err


@pytest.mark.parametrize("argv", [[], ["config"], ["config", "check", "--nope"]])
def test_wrong_usage_exits_2(argv):
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 2


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.strip() == __version__
    assert f'version = "{__version__}"' in (ROOT / "pyproject.toml").read_text()


# -- schema -------------------------------------------------------------------


def test_the_committed_schemas_match_the_models():
    committed = {p.name: p.read_text() for p in (EXAMPLE / ".schema").iterdir()}
    assert committed == schemas(), "run: mela-company-desk config schema --dir config.example"


def test_schema_out(tmp_path, capsys):
    assert main(["config", "schema", "--out", str(tmp_path / "s")]) == 0
    assert len(list((tmp_path / "s").iterdir())) == len(schemas()) == 11


def test_the_schemas_accept_what_check_accepts():
    files = [(p.relative_to(root).as_posix(), yaml.safe_load(p.read_text()))
             for root in (EXAMPLE, *starters()) for p in root.rglob("*.yaml")]
    assert len(files) > 20
    for name, data in [*files, *VALID.items()]:
        assert list(schema_for(name).iter_errors(data)) == [], name


@pytest.mark.parametrize(("name", "key", "value"), [
    ("company.yaml", "curency", "EUR"),
    ("company.yaml", "country", "Italy"),
    ("connectors/erp.yaml", "connection", "postgresql://h/db"),
    ("connectors/erp.yaml", "schedule", "hourly"),
    ("tools/by_month.yaml", "limit", 5000),
])
def test_the_schemas_refuse_what_check_refuses(name, key, value):
    assert list(schema_for(name).iter_errors({**VALID[name], key: value}))


# -- starters -----------------------------------------------------------------


def starters():
    return [STARTERS / "common", *(STARTERS / "business").iterdir(),
            *(STARTERS / "system").iterdir()]


@pytest.mark.parametrize("business", available("business"))
@pytest.mark.parametrize("system", available("system"))
def test_every_business_with_every_system(tmp_path, business, system, capsys):
    argv = ["config", "init", "--dir", str(tmp_path), "--business", business, "--system", system]
    assert main(argv) == 0
    assert main(["config", "check", "--dir", str(tmp_path), "--offline"]) == 0
    assert "1 of 1 connectors enabled, 8 declared tools" in capsys.readouterr().out
    assert (tmp_path / ".schema" / "company.schema.json").is_file()


def test_init_never_overwrites(tmp_path, capsys):
    base = ["config", "init", "--dir", str(tmp_path)]
    assert main([*base, "--business", "retail"]) == 0
    (tmp_path / "company.yaml").write_text("mine")
    assert main([*base, "--business", "retail", "--system", "crm-rest"]) == 0
    assert (tmp_path / "company.yaml").read_text() == "mine"
    assert (tmp_path / "connectors" / "crm.yaml").is_file()
    assert "company.yaml (already there)" in capsys.readouterr().out


def test_two_starters_for_the_same_file_write_nothing(tmp_path, capsys):
    target = tmp_path / "new"
    assert main(["config", "init", "--dir", str(target), "--business", "retail",
                 "--system", "erp-sql", "--system", "erp-export"]) == 2
    assert "both create connectors/erp.yaml" in capsys.readouterr().err
    assert not target.exists()


@pytest.mark.parametrize(("args", "message"), [
    (["--business", "retial"], 'did you mean "retail"?'),
    (["--business", "../common"], "no business starter"),
    (["--system", "crm-rest"], "start it with --business"),
    ([], "choose --business"),
])
def test_init_wrong_usage(tmp_path, args, message, capsys):
    assert main(["config", "init", "--dir", str(tmp_path), *args]) == 2
    assert message in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_init_list(capsys):
    assert main(["config", "init", "--list"]) == 0
    out = capsys.readouterr().out
    assert "manufacturing" in out and "einvoice-fatturapa" in out


def test_every_variable_we_ship_is_in_env_example():
    listed = (ROOT / ".env.example").read_text()
    for root in (EXAMPLE, *starters()):
        for path in root.rglob("*.yaml"):
            for name in references(path.read_text()):
                assert f"\n{name}=" in listed, (path, name)


def test_the_example_has_the_ready_made_buttons():
    for path in (STARTERS / "common" / "tools").iterdir():
        assert (EXAMPLE / "tools" / path.name).read_text() == path.read_text(), path.name
    assert (EXAMPLE / "desk.yaml").read_text() == (
        STARTERS / "business" / "manufacturing" / "desk.yaml").read_text()
