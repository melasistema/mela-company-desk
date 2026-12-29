"""Files, YAML, environment variables and secrets."""

import copy
import re
from pathlib import Path

import pytest
import yaml
from conftest import DELETE, ENV, VALID

from mela_company_desk.config import ConfigError, config_dir, load
from mela_company_desk.config.schedules import AtTime, Every
from mela_company_desk.config.tools import sql_params

# -- files --------------------------------------------------------------------


def test_missing_folder(folder):
    folder.root = folder.root / "nowhere"
    assert "does not exist" in folder.errors()[0]


@pytest.mark.parametrize("name", ["company", "identity", "metrics", "roles"])
def test_required_files(folder, name):
    (folder.root / f"{name}.yaml").unlink()
    assert f"{name}.yaml: this file is required" in folder.errors()


def test_without_llm_yaml_nothing_can_name_a_provider(folder):
    (folder.root / "llm.yaml").unlink()
    assert folder.errors() == [
        "schedules.yaml: briefing.provider: there is no llm.yaml, so there is no provider to name"]
    folder.set("schedules.yaml", "briefing", "provider", DELETE)
    config, problems = folder.check()
    assert problems == [] and config.limits.max_tool_rows == 200


@pytest.mark.parametrize("name", ["schedules", "notify", "instructions"])
def test_optional_files(folder, name):
    (folder.root / f"{name}.yaml").unlink()
    assert folder.errors() == []


@pytest.mark.parametrize(("name", "message"), [
    ("metric.yaml", 'unknown file; did you mean "metrics.yaml"?'),
    ("company.yml", 'unknown file; did you mean "company.yaml"?'),
    ("conectors/erp.yaml", 'unknown folder; did you mean "connectors"?'),
    ("tools/x.yml", "only .yaml files"),
    ("tools/deep/x.yaml", "only .yaml files"),
])
def test_unknown_files_and_folders(folder, name, message):
    folder.write(name, "a: b\n")
    assert len(folder.errors()) == 1
    assert message in folder.errors()[0]


def test_files_that_are_not_config_are_left_alone(folder):
    for name in (".DS_Store", ".schema/x.json", "data/erp/a.csv", "README.md",
                 "connectors/.hidden.yaml"):
        folder.write(name, "x")
    assert folder.errors() == []


def test_config_dir_order():
    assert str(config_dir("given", {"MELA_CONFIG_DIR": "env"})) == "given"
    assert str(config_dir(None, {"MELA_CONFIG_DIR": "env"})) == "env"
    assert str(config_dir(None, {})) == "config"


def test_load_returns_typed_values_or_raises(folder):
    config = load(folder.root, ENV)
    assert config.schedules.briefing.when == AtTime(0, 7, 0)
    assert config.schedules.alert.when == AtTime(None, 6, 30)
    assert config.connectors["erp"].schedule == Every(15)
    assert config.resolve("data/x") == folder.root / "data/x"
    assert str(config.resolve("/mnt/x")) == "/mnt/x"

    folder.set("company.yaml", "country", "Italy")
    with pytest.raises(ConfigError, match="company.yaml: country"):
        load(folder.root, ENV)


# -- YAML ---------------------------------------------------------------------


@pytest.mark.parametrize(("text", "message"), [
    ("name: a\nname: b\n", "name: this key is written twice"),
    ("name: a\nlist:\n  - x: 1\n    x: 2\n", "list[0].x: this key is written twice"),
    ("on: a\n", "on: YAML does not read this key as text"),
    ("? [a]\n: b\n", "plain text"),
    ("- a\n", "should be a group of settings"),
    ("name: [a\n", "not valid YAML"),
    ("name: 2026-13-45\n", "not valid YAML"),
    ("a: &x 1\nb: *x\n", "aliases"),
    ("name: !!python/object/apply:os.system ['true']\n", "not valid YAML"),
])
def test_yaml_problems(folder, text, message):
    folder.write("company.yaml", text)
    assert message in "\n".join(folder.errors())


def test_a_key_id_of_digits_only_has_to_be_quoted(folder):
    folder.write("roles.yaml", "api_keys:\n  012345670123: [finance]\n")
    assert "write it in quotes" in folder.errors()[0]
    folder.write("roles.yaml", "api_keys:\n  '012345670123': [finance]\n")
    assert folder.errors() == []


def test_not_utf8(folder):
    (folder.root / "company.yaml").write_bytes(b"name: \xff\xfe\n")
    assert "not UTF-8" in folder.errors()[0]


# -- environment variables ----------------------------------------------------


def test_variables_are_expanded_and_secrets_stay_hidden(folder):
    folder.set("llm.yaml", "providers", "local", "model", "${MODEL}-4bit")
    config, problems = folder.check(env={**ENV, "MODEL": "qwen"})
    assert problems == []
    provider = config.llm.providers["local"]
    assert provider.model == "qwen-4bit"
    assert provider.api_key.get_secret_value() == ENV["LLM_KEY"]
    assert ENV["LLM_KEY"] not in repr(config)
    assert "hunter2" not in repr(config)


def test_a_value_cannot_add_settings(folder):
    folder.set("company.yaml", "name", "${NAME}")
    text = 'x"\ncountry: DE\n'
    config, problems = folder.check(env={**ENV, "NAME": text})
    assert problems == []
    assert (config.company.name, config.company.country) == (text, "IT")


@pytest.mark.parametrize("env", [{}, {"LLM_KEY": ""}])
def test_unset_or_empty_variable(folder, env):
    env = {**{k: v for k, v in ENV.items() if k != "LLM_KEY"}, **env}
    expected = "llm.yaml: providers.local.api_key: the environment variable LLM_KEY is not set"
    assert folder.errors(env=env)[0].startswith(expected)
    assert folder.errors(env=env, offline=True) == []
    assert folder.warnings(env=env, offline=True) == [expected]


def test_an_unset_variable_in_a_url_is_reported_once(folder):
    folder.set("connectors/crm.yaml", "base_url", "${CRM_URL}")
    assert len(folder.errors()) == 1
    assert "CRM_URL is not set" in folder.errors()[0]


def test_a_disabled_connector_is_checked_but_needs_no_variables(folder):
    env = {k: v for k, v in ENV.items() if k != "ERP_URL"}
    folder.set("connectors/erp.yaml", "enabled", False)
    assert folder.errors(env=env) == []
    folder.set("connectors/erp.yaml", "conection", "x")
    assert "conection: unknown key" in folder.errors(env=env)[0]


@pytest.mark.parametrize("text", ["${A-B}", "${}", "a ${"])
def test_malformed_reference(folder, text):
    folder.set("company.yaml", "name", text)
    assert "written ${NAME}" in folder.errors()[0]


@pytest.mark.parametrize(("file", "keys"), [
    ("connectors/erp.yaml", ("entities", "companies", "table")),
    ("tools/by_month.yaml", ("description",)),
])
def test_no_expansion_in_sql_or_text_for_the_model(folder, file, keys):
    folder.set(file, *keys, "x ${LLM_KEY}")
    assert "${ENV_VAR} is not allowed here" in folder.errors()[0]


def test_no_expansion_in_a_query_or_a_tools_sql(folder):
    entity = folder.files["connectors/erp.yaml"]["entities"]["companies"]
    del entity["table"]
    folder.set("connectors/erp.yaml", "entities", "companies", "query", "SELECT ${LLM_KEY}")
    folder.set("tools/by_month.yaml", "sql", "SELECT :months, ${LLM_KEY}")
    assert ["not allowed" in e for e in folder.errors()] == [True, True]


# -- secrets ------------------------------------------------------------------

SECRET = "Tr0ub4dor-literal"


@pytest.mark.parametrize(("file", "keys"), [
    ("llm.yaml", ("providers", "local", "api_key")),
    ("llm.yaml", ("providers", "claude", "api_key")),
    ("connectors/erp.yaml", ("connection",)),
    ("connectors/crm.yaml", ("auth", "token")),
    ("notify.yaml", ("webhooks", 0, "url")),
])
@pytest.mark.parametrize("value", [SECRET, SECRET + "${LLM_KEY}", "$LLM_KEY", 12345, ""])
def test_a_secret_must_be_a_reference(folder, file, keys, value):
    folder.set(file, *keys, value)
    errors = folder.errors()
    assert len(errors) == 1
    assert "must be written as ${ENV_VAR}" in errors[0]
    assert SECRET not in errors[0]


@pytest.mark.parametrize(("file", "keys", "value"), [
    ("connectors/crm.yaml", ("base_url",), f"https://me:{SECRET}@crm.example.com"),
    ("connectors/crm.yaml", ("base_url",), "https://me:${CRM_TOKEN}@crm.example.com"),
    ("connectors/sdi.yaml", ("path",), f"smb://me:{SECRET}@nas/share"),
    ("instructions.yaml", ("business",), f"db is postgresql://u:{SECRET}@h/db"),
    ("company.yaml", ("name",), "sk-" + "a1b2c3d4" * 4),
    ("instructions.yaml", ("business",), "https://hooks.slack.com/services/T0/B0/x"),
])
def test_a_secret_in_an_ordinary_setting(folder, file, keys, value):
    folder.set(file, *keys, value)
    errors = folder.errors()
    assert len(errors) == 1
    assert "must be written as ${ENV_VAR}" in errors[0]
    assert SECRET not in errors[0]


def test_a_password_that_arrives_through_a_url_variable(folder):
    folder.set("connectors/crm.yaml", "base_url", "${CRM_URL}")
    errors = folder.errors(env={**ENV, "CRM_URL": f"https://me:{SECRET}@crm.example.com"})
    assert len(errors) == 1
    assert SECRET not in errors[0]


def _paths(data, loc=()):
    if isinstance(data, dict | list):
        for key, value in data.items() if isinstance(data, dict) else enumerate(data):
            yield (*loc, key)
            yield from _paths(value, (*loc, key))


@pytest.mark.parametrize("file", VALID)
@pytest.mark.parametrize("value", [SECRET, [SECRET], {"k": SECRET}])
def test_no_message_ever_repeats_a_value(folder, file, value):
    original = copy.deepcopy(folder.files[file])
    for path in list(_paths(original)):
        folder.files[file] = copy.deepcopy(original)
        folder.set(file, *path, value)
        for problem in folder.check()[1]:
            # Names that point at something else are named back, by design.
            if "there is no" in str(problem) or "gives access" in str(problem):
                continue
            assert SECRET not in str(problem), path


@pytest.mark.parametrize("text", [f"api_key: {SECRET}: x\n", f"a: [{SECRET}\nb: c\n"])
def test_a_yaml_error_does_not_quote_the_line(folder, text):
    folder.write("llm.yaml", text)
    assert folder.errors()
    assert SECRET not in "\n".join(folder.errors())


ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("path", [
    "config.example/llm.yaml", "src/mela_company_desk/starters/common/llm.yaml"])
def test_the_keys_of_the_models_have_two_names(path):
    names = set(re.findall(r"\$\{(\w+)\}", (ROOT / path).read_text()))
    assert names == {"LOCAL_LLM_KEY", "LLM_API_KEY"}
    example = (ROOT / ".env.example").read_text().splitlines()
    assert {f"{name}=" for name in names} <= set(example)


@pytest.mark.skipif(not (ROOT / "docker-compose.yml").exists(), reason="not in the image")
@pytest.mark.parametrize("service", ["api", "indexer"])
def test_compose_passes_both_keys_of_the_models(service):
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    assert {"LOCAL_LLM_KEY", "LLM_API_KEY"} <= set(services[service]["environment"])


# -- SQL parameters -----------------------------------------------------------


@pytest.mark.parametrize(("sql", "params"), [
    ("SELECT :a, x::date, :b_2", {"a", "b_2"}),
    ("SELECT ':a', \":b\", 'it''s :c' -- :d\n/* :e\n:f */, :g", {"g"}),
    ("SELECT (:a)::int", {"a"}),
])
def test_sql_params(sql, params):
    assert sql_params(sql) == params
