"""scripts/certify_partitioned.py safety contract (ARCH-31-03): cluster
identity before any database operation, guaranteed cleanup, and no
partition may pass without executing a test. No database needed."""
from pathlib import Path

import pytest

from scripts import certify_partitioned as cp

IDENTIFIER = "7300000000000000001"


class _Result:
    def __init__(self, value):
        self.value = value

    def mappings(self):
        return self

    def one(self):
        return self.value

    def scalar_one(self):
        return self.value


class _Conn:
    def __init__(self, engine):
        self.engine = engine

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, params=None):
        sql = str(statement)
        self.engine.statements.append(sql)
        if "pg_control_system" in sql:
            return _Result(self.engine.cluster)
        if "starts_with(datname" in sql:
            return _Result(self.engine.leftover)
        if "pg_tables" in sql:
            return _Result(0)
        return _Result(None)


class _Engine:
    def __init__(self, cluster, leftover=0):
        self.cluster, self.leftover, self.statements, self.disposed = cluster, leftover, [], False

    def connect(self):
        return _Conn(self)

    def dispose(self):
        self.disposed = True


def _cluster(**overrides):
    return {"system_identifier": IDENTIFIER, "address": "127.0.0.1", "port": 5, "superuser": True, "major": 17,
            "databases": ["postgres", "template0", "template1"]} | overrides


# --- cluster identity -----------------------------------------------------------

def test_verify_cluster_accepts_the_fresh_disposable_cluster():
    assert cp.verify_cluster(_Conn(_Engine(_cluster())), IDENTIFIER, 17) == 17


@pytest.mark.parametrize("override, reason", [
    ({"system_identifier": "7300000000000000002"}, "system identifier"),
    ({"address": "10.0.0.5"}, "loopback"),
    ({"address": "172.17.0.2"}, "loopback"),      # a bridge address nobody declared
    ({"address": None}, "loopback"),
    ({"superuser": False}, "superuser"),
    ({"databases": ["postgres", "template0", "template1", "calitrans_prod"]}, "not fresh"),
    ({"major": 16}, "expected 17"),
])
def test_verify_cluster_rejects_any_other_cluster(override, reason):
    with pytest.raises(cp.ClusterRejected, match=reason):
        cp.verify_cluster(_Conn(_Engine(_cluster(**override))), IDENTIFIER, 17)


# --- ARCH-31-03 (final): Docker reports its bridge address, not loopback -----------

BRIDGE = "172.17.0.2"


def test_verify_cluster_accepts_the_declared_container_bridge_address():
    cluster = _cluster(address=BRIDGE)
    assert cp.verify_cluster(_Conn(_Engine(cluster)), IDENTIFIER, 17, BRIDGE) == 17


@pytest.mark.parametrize("override, reason", [
    ({"address": "172.17.0.3"}, "loopback"),       # another container than the declared one
    ({"address": None}, "loopback"),
    ({"system_identifier": "7300000000000000002"}, "system identifier"),
    ({"superuser": False}, "superuser"),
    ({"databases": ["postgres", "template0", "template1", "calitrans_prod"]}, "not fresh"),
    ({"major": 16}, "expected 17"),
])
def test_declared_bridge_address_keeps_every_other_identity_check(override, reason):
    with pytest.raises(cp.ClusterRejected, match=reason):
        cp.verify_cluster(_Conn(_Engine(_cluster(address=BRIDGE) | override)), IDENTIFIER, 17, BRIDGE)


@pytest.mark.parametrize("value", ["8.8.8.8", "0.0.0.0", "127.0.0.1", "::", "not-an-ip",
                                   "172.17.0.2/16", "224.0.0.1"])
def test_only_a_private_container_address_can_be_declared(value):
    with pytest.raises(cp.ClusterRejected):
        cp.container_server_address(value)
    assert cp.container_server_address("") is None and cp.container_server_address(None) is None
    assert cp.container_server_address("fd00::5") == "fd00::5"


def test_invalid_declared_address_fails_before_any_connection(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: pytest.fail("must not connect"))
    assert cp.run("postgresql://u:p@127.0.0.1:5/postgres", [], [], expected_system_identifier=IDENTIFIER,
                  expected_server_address="8.8.8.8") == 1


def test_non_loopback_admin_url_is_rejected_even_with_a_declared_address(monkeypatch):
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: pytest.fail("must not connect"))
    assert cp.run(f"postgresql://u:p@{BRIDGE}:5432/postgres", [], [], expected_system_identifier=IDENTIFIER,
                  expected_server_address=BRIDGE) == 1


def test_main_passes_the_declared_address(monkeypatch):
    seen = {}
    monkeypatch.setenv("CERT_ADMIN_DATABASE_URL", "postgresql://u:p@127.0.0.1:5/postgres")
    monkeypatch.setenv("CERT_CLUSTER_SYSTEM_IDENTIFIER", IDENTIFIER)
    monkeypatch.setenv("CERT_EXPECTED_SERVER_ADDRESS", BRIDGE)
    monkeypatch.setattr(cp, "run", lambda *a, **k: seen.update(k) or 0)
    assert cp.main(["--only", "tests/test_certify_partitioned.py"]) == 0
    assert seen["expected_server_address"] == BRIDGE


def test_partition_environment_never_carries_the_declared_address(monkeypatch):
    monkeypatch.setenv("CERT_EXPECTED_SERVER_ADDRESS", BRIDGE)
    assert "CERT_EXPECTED_SERVER_ADDRESS" not in cp._base_environment()


def test_rejected_cluster_gets_no_database_operation(monkeypatch, tmp_path):
    engine = _Engine(_cluster(system_identifier="other"))
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: engine)
    monkeypatch.setattr(cp, "_pytest", lambda *a, **k: pytest.fail("pytest must not run"))
    test_file = tmp_path / "test_x.py"
    test_file.write_text("def test_x(): pass\n")
    monkeypatch.setattr(cp, "REPO_ROOT", tmp_path)
    assert cp.run("postgresql://u:p@127.0.0.1:5/postgres", [test_file], [],
                  expected_system_identifier=IDENTIFIER) == 1
    assert not [s for s in engine.statements if "create database" in s or "drop database" in s]


# --- LC-01B.3A-R2 (P2-01): the verified server handed to the partitions ------------------

def test_the_verified_server_allows_only_a_containers_port_translation():
    def verified(**server):
        return cp.verified_server(_Conn(_Engine(_cluster(**server))), 51269)
    assert verified(port=51269) == f"{IDENTIFIER}@127.0.0.1:51269"
    assert verified(address=BRIDGE, port=5432) == f"{IDENTIFIER}@{BRIDGE}:5432"
    for undeclared in ({"port": 5432}, {"address": "::1", "port": 5432}, {"address": None, "port": None}):
        with pytest.raises(cp.ClusterRejected, match="another port"):
            verified(**undeclared)


def test_partitions_get_the_verified_server_and_never_an_inherited_one(monkeypatch, tmp_path):
    monkeypatch.setenv(cp.PARTITION_SERVER, "forged@127.0.0.1:1")
    assert cp.PARTITION_SERVER not in cp._base_environment()
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: _Engine(_cluster(address=BRIDGE, port=5432)))
    module = tmp_path / "tests" / "integration" / "test_a.py"
    module.parent.mkdir(parents=True)
    module.write_text("def test_x(): pass\n")
    monkeypatch.setattr(cp, "REPO_ROOT", tmp_path)
    seen = {}
    monkeypatch.setattr(cp, "_pytest", lambda files, env, extra, junit: seen.update(env) or _junit(junit, 1, 0) and 0)
    assert cp.run("postgresql://u:p@127.0.0.1:51269/postgres", [module], [], expected_system_identifier=IDENTIFIER,
                  expected_server_address=BRIDGE) == 0
    assert seen[cp.PARTITION_SERVER] == f"{IDENTIFIER}@{BRIDGE}:5432"


# --- zero-test partitions -----------------------------------------------------------

def _junit(path: Path, tests: int, skipped: int) -> Path:
    path.write_text(f'<testsuites><testsuite name="pytest" tests="{tests}" skipped="{skipped}" '
                    'failures="0" errors="0"/></testsuites>')
    return path


@pytest.mark.parametrize("code, tests, skipped, passed", [
    (0, 3, 1, True),
    (5, 0, 0, False),        # nothing collected
    (0, 4, 4, False),        # everything skipped: the database wiring is missing
    (1, 3, 0, False),
])
def test_partition_outcome_requires_executed_tests(tmp_path, code, tests, skipped, passed):
    assert cp.partition_outcome(code, _junit(tmp_path / "r.xml", tests, skipped))[0] is passed


def test_partition_without_a_report_fails(tmp_path):
    assert cp.partition_outcome(0, tmp_path / "missing.xml") == (False, "no executed tests (0 skipped)")


# --- cleanup on failure ---------------------------------------------------------------

@pytest.mark.parametrize("failure", [RuntimeError("pytest crashed"), KeyboardInterrupt(), SystemExit(143)])
def test_partition_databases_are_dropped_on_failure(monkeypatch, tmp_path, failure):
    engine = _Engine(_cluster())
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: engine)
    tests = tmp_path / "tests" / "integration"
    tests.mkdir(parents=True)
    first, second = tests / "test_a.py", tests / "test_b.py"
    for module in (first, second):
        module.write_text("def test_x(): pass\n")
    monkeypatch.setattr(cp, "REPO_ROOT", tmp_path)

    def crash(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(cp, "_pytest", crash)
    with pytest.raises(type(failure)):
        cp.run("postgresql://u:p@127.0.0.1:5/postgres", [first, second], [],
               expected_system_identifier=IDENTIFIER)
    created = [s for s in engine.statements if "create database" in s]
    dropped = [s for s in engine.statements if "drop database" in s]
    assert len(created) == 1 and dropped                      # the one created database was dropped
    assert any("starts_with(datname" in s for s in engine.statements)   # and absence verified
    assert engine.disposed


def test_leftover_partition_database_fails_an_otherwise_passing_run(monkeypatch, tmp_path, capsys):
    engine = _Engine(_cluster(), leftover=1)
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: engine)
    plain = tmp_path / "tests" / "test_plain.py"
    plain.parent.mkdir()
    plain.write_text("def test_x(): pass\n")
    monkeypatch.setattr(cp, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cp, "_pytest", lambda files, env, extra, junit: _junit(junit, 1, 0) and 0)
    assert cp.run("postgresql://u:p@127.0.0.1:5/postgres", [plain], [], expected_system_identifier=IDENTIFIER) == 1
    assert "could not be removed" in capsys.readouterr().err


def test_no_partitions_is_a_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "create_engine", lambda *a, **k: _Engine(_cluster()))
    monkeypatch.setattr(cp, "REPO_ROOT", tmp_path)
    assert cp.run("postgresql://u:p@127.0.0.1:5/postgres", [], [], expected_system_identifier=IDENTIFIER) == 1
