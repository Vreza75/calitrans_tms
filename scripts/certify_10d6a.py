"""Start, verify and remove a local 10D-6A certification stack."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DOCKER = ("docker", "--host=unix:///var/run/docker.sock")


def run(*args, env, cwd=ROOT, data=None, capture=False):
    return subprocess.run(
        args, cwd=cwd, env=env, input=data, capture_output=capture,
        text=True, check=True, timeout=240,
    ).stdout


def jwt(secret, role):
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = encode(b'{"alg":"HS256","typ":"JWT"}')
    claims = encode(json.dumps({"role": role, "exp": int(time.time()) + 3600}).encode())
    message = f"{header}.{claims}"
    signature = hmac.digest(secret.encode(), message.encode(), "sha256")
    return f"{message}.{encode(signature)}"


def wait_for(check, label):
    for _ in range(80):
        if check():
            return
        time.sleep(0.5)
    raise RuntimeError(f"{label} did not become ready")


class Stack:
    def __init__(self, directory, base_env):
        self.directory = directory
        self.env = base_env
        self.name = f"ct-cert-{secrets.token_hex(8)}"
        self.network = None
        self.containers = []
        self.browser = None
        self.api = None
        self.api_port = None
        self.web_port = None

    def docker(self, *args, data=None):
        return run(*DOCKER, *args, env=self.env, data=data, capture=True).strip()

    def start(self, service, image, *, options=(), variables=None):
        variables = variables or {}
        name = f"{self.name}-{service}"
        # Create first so cleanup owns the container even if Docker start fails.
        resource = run(
            *DOCKER, "create", "--name", name, "--network", self.network,
            "--network-alias", service, *options,
            *[arg for key in variables for arg in ("-e", key)], image,
            env={**self.env, **variables}, capture=True,
        ).strip()
        self.containers.append(resource)
        self.docker("start", resource)
        return resource

    def port(self, resource, internal):
        mapping = self.docker("port", resource, f"{internal}/tcp")
        host, _, port = mapping.rpartition(":")
        if host != "127.0.0.1" or not port.isdecimal() or int(port) == 5433:
            raise RuntimeError("Docker did not assign an allowed loopback port")
        return int(port)

    def close(self):
        if self.browser is not None:
            try:
                os.killpg(self.browser.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.browser.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(self.browser.pid, signal.SIGKILL)
                self.browser.wait()
        if self.api is not None:
            self.api.terminate()
            try:
                self.api.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.api.kill()
                self.api.wait()
        failures = []
        volumes = set()
        for resource in reversed(self.containers):
            try:
                mounts = json.loads(self.docker("inspect", "--format", "{{json .Mounts}}", resource))
                volumes.update(m["Name"] for m in mounts if m["Type"] == "volume")
                self.docker("rm", "-fv", resource)
            except (subprocess.SubprocessError, ValueError):
                failures.append(f"container {resource[:12]}")
        if self.network:
            try:
                self.docker("network", "rm", self.network)
            except subprocess.SubprocessError:
                failures.append("network")
        # List instead of treating arbitrary Docker errors as proof of absence.
        for kind, owned in (("container", self.containers), ("network", [self.network]), ("volume", volumes)):
            args = ("--no-trunc", "--format", "{{.ID}}") if kind != "volume" else ("--format", "{{.Name}}")
            ids = self.docker(kind, "ls", *(("-a",) if kind == "container" else ()), *args).splitlines()
            if set(ids).intersection(owned):
                failures.append(f"remaining {kind}")
        for port in (self.api_port, self.web_port):
            if port:
                with socket.socket() as check:
                    if check.connect_ex(("127.0.0.1", port)) == 0:
                        failures.append(f"listener on {port}")
        if failures:
            raise RuntimeError("Cleanup verification failed: " + ", ".join(failures))
        print("Cleanup verified: owned containers, volumes, network and app listeners absent", flush=True)

    def exercise(self, fail_after_db, *, stage_b=False, stage_b_db=False, stage_b_legacy=False, stage_c=False):
        self.network = self.docker("network", "create", self.name)
        token = secrets.token_hex(16)
        db_name = f"calitrans_disposable_{token}"
        password = secrets.token_hex(24)
        pg = self.start("db", "postgres:17", options=("-p", "127.0.0.1::5432"),
                        variables={"POSTGRES_PASSWORD": password, "POSTGRES_DB": db_name})
        port = self.port(pg, 5432)
        dsn = f"postgresql://postgres:{password}@127.0.0.1:{port}/{db_name}"

        def psql(database, sql):
            return self.docker("exec", "-i", pg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
                               "-U", "postgres", "-d", database, data=sql)

        def ready():
            try:
                return self.docker("exec", pg, "pg_isready", "-h", "127.0.0.1", "-U", "postgres") != ""
            except subprocess.CalledProcessError:
                return False

        wait_for(ready, "PostgreSQL")
        mounts = json.loads(self.docker("inspect", "--format", "{{json .Mounts}}", pg))
        if len(mounts) != 1 or mounts[0]["Type"] != "volume" or mounts[0]["Destination"] != "/var/lib/postgresql/data":
            raise RuntimeError("PostgreSQL is missing its isolated data volume")
        identity = psql(db_name, """
            SELECT current_database(), current_setting('server_version_num')::int / 10000,
                   (SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema'));
        """)
        if identity != f"{db_name}|17|0":
            raise RuntimeError("Expected an empty PostgreSQL 17 application database")
        print("Verified fresh PostgreSQL 17, owned data volume and literal loopback binding", flush=True)
        psql(db_name, f"""
            CREATE SCHEMA calitrans_test_guard;
            CREATE TABLE calitrans_test_guard.identity
                (singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), token text NOT NULL);
            INSERT INTO calitrans_test_guard.identity(token) VALUES ('{token}');
        """)
        if fail_after_db:
            raise RuntimeError("Controlled setup failure after disposable database creation")

        app_env = {
            **self.env, "DATABASE_URL": dsn, "MIGRATION_TEST_DATABASE_URL": dsn,
            "CALITRANS_QA_DATABASE_IDENTITY": f"127.0.0.1:{port}/{db_name}",
            "CALITRANS_DESTRUCTIVE_TEST_TOKEN": token,
            "CALITRANS_ALLOW_QA_DATA": "YES_I_UNDERSTAND_QA_DATA_ONLY",
            "CALITRANS_E2E_LIVE_CONFIRMED": "1", "CALITRANS_E2E_PYTHON_EXE": sys.executable,
            "API_AUTH_DEV_MODE": "false", "OWNER_OPERATOR_FEATURES_ENABLED": "false",
            "SMS_ENABLED": "false", "SESSION_SECRET_KEY": secrets.token_hex(32),
        }
        output = run(sys.executable, "-c", """
import os
from db_client import require_destructive_test_target
from scripts.run_migrations import run
dsn = os.environ["DATABASE_URL"]
require_destructive_test_target(dsn)
raise SystemExit(run(dsn))
""", env=app_env, capture=True)
        print(output.replace(token, "[run-id]"), end="", flush=True)
        output = run(sys.executable, "-m", "scripts.verify_schema", env=app_env, capture=True)
        print(output.replace(token, "[run-id]"), end="", flush=True)
        if stage_b_db:
            run(sys.executable, "-m", "pytest", "-q",
                "tests/integration/test_owner_operator_enrollment_application.py",
                "tests/integration/test_owner_operator_compliance_application.py",
                "tests/integration/test_owner_operator_assignment_application.py",
                "tests/test_dispatch_transition_concurrency.py", env=app_env)
            return

        run(sys.executable, "-c", """
import re
from pathlib import Path
from application.auth.password import hash_password
from repositories.user_repo import create_user
values = dict(re.findall(r'export const (DISPATCHER_\w+) = "([^"]+)";',
    Path("web/e2e/fixtures/synthetic-credentials.ts").read_text()))
create_user(email=values["DISPATCHER_EMAIL"], display_name="Synthetic Dispatcher",
            password_hash=hash_password(values["DISPATCHER_PASSWORD"]), role="dispatcher")
""", env=app_env)

        dataset = f"roundtrip-{secrets.token_hex(6)}"
        for action in ("seed", "validate", "cleanup"):
            run(sys.executable, "-m", "scripts.sample_data", action, "--dataset", dataset,
                "--environment", "test", "--database-url-stdin", "--disposable-test",
                env=app_env, data=dsn + "\n", capture=True)
        if psql(db_name, f"""
            SELECT (SELECT count(*) FROM order_intake WHERE source_subject LIKE '%{dataset}%')
                 + (SELECT count(*) FROM domain_events WHERE aggregate_id = '{dataset}');
        """) != "0":
            raise RuntimeError("Disposable sample-data cleanup left its marker or event")
        print("Verified guarded sample-data seed, validate and cleanup round trip", flush=True)

        if stage_b or stage_b_legacy or stage_c:
            for key in ("CERT_MANAGER_PASSWORD", "CERT_ACCOUNTING_PASSWORD"):
                app_env[key] = secrets.token_hex(24)
            run(sys.executable, "-c", """
import os
import re
from pathlib import Path
from application.auth.password import hash_password
from repositories.user_repo import create_user
legacy = os.environ["CERT_LEGACY_INBOX"] == "1"
roles = ("accounting",) if legacy else ("manager", "accounting")
for role in roles:
    password = os.environ["CERT_" + role.upper() + "_PASSWORD"]
    if legacy:
        # The existing Inbox accounting fixture shares the dispatcher fixture password.
        fixture = Path("web/e2e/fixtures/synthetic-credentials.ts").read_text()
        password = re.search(r'DISPATCHER_PASSWORD = "([^"]+)"', fixture).group(1)
    create_user(email=f"{role}.synthetic-qa@calitrans.invalid", display_name=f"Synthetic {role}",
                password_hash=hash_password(password), role=role)
""", env={**app_env, "CERT_LEGACY_INBOX": "1" if stage_b_legacy else "0"})

        rest_password = secrets.token_hex(24)
        psql(db_name, f"""
            CREATE ROLE cert_rest LOGIN NOINHERIT PASSWORD '{rest_password}';
            CREATE ROLE cert_anon NOLOGIN;
            CREATE ROLE service_role NOLOGIN;
            GRANT cert_anon, service_role TO cert_rest;
            GRANT USAGE ON SCHEMA public TO service_role;
            GRANT SELECT (id, aggregate_id, payload) ON domain_events TO service_role;
            CREATE DATABASE realtime;
        """)
        psql("realtime", "CREATE SCHEMA _realtime; CREATE SCHEMA realtime;")
        jwt_secret = secrets.token_hex(32)
        anon = jwt(jwt_secret, "anon")
        service_key = jwt(jwt_secret, "service_role")
        self.start("rest", "postgrest/postgrest:v14.5", variables={
            "PGRST_DB_URI": f"postgresql://cert_rest:{rest_password}@db/{db_name}",
            "PGRST_DB_SCHEMAS": "public", "PGRST_DB_ANON_ROLE": "cert_anon",
            "PGRST_JWT_SECRET": jwt_secret,
        })
        self.start("realtime", "supabase/realtime:v2.177.1", variables={
            "PORT": "4000", "DB_HOST": "db", "DB_PORT": "5432", "DB_USER": "postgres",
            "DB_PASSWORD": password, "DB_NAME": "realtime", "DB_AFTER_CONNECT_QUERY": "SET search_path TO _realtime",
            "DB_ENC_KEY": secrets.token_hex(8), "API_JWT_SECRET": jwt_secret,
            "METRICS_JWT_SECRET": jwt_secret, "SECRET_KEY_BASE": secrets.token_hex(48),
            "APP_NAME": "realtime", "SEED_SELF_HOST": "true", "RUN_JANITOR": "true",
            "ERL_AFLAGS": "-proto_dist inet_tcp", "GEN_RPC_SOCKET_IP": "127.0.0.1",
            "CLUSTER_STRATEGIES": "",
        })
        cert = self.directory / "cert.pem"
        key = self.directory / "key.pem"
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", str(key), "-out", str(cert), env=self.env, capture=True)
        gateway_config = ROOT / "scripts" / "certification_gateway.conf"
        gateway_controls = ()
        if stage_c:
            controls = self.directory / "controls"
            controls.mkdir()
            controls.chmod(0o755)  # Nginx workers must be able to stat the fault sentinel.
            gateway_controls = ("-v", f"{controls}:/run/cert-controls:ro")
            app_env["CALITRANS_E2E_STAGE_C_CONTROLS"] = str(controls)
        gateway = self.start("gateway", "nginx:1.28-alpine", options=(
            "-p", "127.0.0.1::443", *gateway_controls,
            "-v", f"{gateway_config}:/etc/nginx/conf.d/default.conf:ro",
            "-v", f"{cert}:/run/cert.pem:ro", "-v", f"{key}:/run/key.pem:ro",
        ))
        origin = f"https://127.0.0.1:{self.port(gateway, 443)}"
        pem = run("openssl", "x509", "-in", str(cert), "-pubkey", "-noout", env=self.env, capture=True)
        context = ssl.create_default_context(cafile=str(cert))
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        public_key = base64.b64decode("".join(pem.splitlines()[1:-1]))
        spki = base64.b64encode(hashlib.sha256(public_key).digest()).decode()

        def http_ready(url, status, *, request_headers=None, tls=None):
            try:
                request = urllib.request.Request(url, headers=request_headers or {})
                with urllib.request.urlopen(request, context=tls, timeout=2) as response:
                    return response.status == status
            except urllib.error.HTTPError as exc:
                return exc.code == status
            except (OSError, urllib.error.URLError):
                return False

        wait_for(lambda: http_ready(f"{origin}/certification/realtime-health", 200,
                                    request_headers={"Authorization": f"Bearer {anon}"}, tls=context),
                 "Realtime tenant")
        # A prebound socket guarantees that readiness cannot come from a standing API.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            self.api_port = listener.getsockname()[1]
            with socket.socket() as web_port:
                web_port.bind(("127.0.0.1", 0))
                self.web_port = web_port.getsockname()[1]
            web_origin = f"http://127.0.0.1:{self.web_port}"
            api_origin = f"http://127.0.0.1:{self.api_port}"
            app_env.update({
                "CORS_ALLOWED_ORIGINS": web_origin,
                "NEXT_PUBLIC_API_BASE_URL": api_origin, "CALITRANS_E2E_API_ORIGIN": api_origin,
                "NEXT_PUBLIC_SUPABASE_URL": origin, "CALITRANS_E2E_SUPABASE_ORIGIN": origin,
                "NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY": anon,
                "CALITRANS_E2E_SUPABASE_SERVICE_ROLE_KEY": service_key,
                "CALITRANS_E2E_SUPABASE_CERT_SHA256": digest,
                "CALITRANS_E2E_SUPABASE_CA_FILE": str(cert),
                "CALITRANS_E2E_BROWSER_CERT_SPKI": spki,
                "CALITRANS_E2E_WEB_PORT": str(self.web_port),
                "REALTIME_ENABLED": "true",
            })
            api_env = app_env
            if stage_b or stage_c:
                api_env = {**app_env, "OWNER_OPERATOR_FEATURES_ENABLED": "true",
                           "OWNER_OPERATOR_ELIGIBILITY_ENFORCED": "true",
                           "OWNER_OPERATOR_WORKSPACE_VISIBLE": "true",
                           "REALTIME_ENABLED": "true" if stage_c else "false"}
            if stage_c:
                app_env["CALITRANS_E2E_STAGE_C"] = "1"
            if stage_b:
                app_env.update(CALITRANS_E2E_STAGE_B="1", NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY="")
            # Uvicorn passes this descriptor to asyncio; the parent closes its copy.
            self.api = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "api.main:app", "--fd", str(listener.fileno()),
                 "--no-access-log"], cwd=ROOT, env=api_env, pass_fds=(listener.fileno(),),
            )
        wait_for(lambda: http_ready(f"{api_origin}/api/v1/me", 401), "FastAPI")
        selection = (
            ["owner-operator-live.spec.ts"] if stage_b else
            ["inbox-realtime.spec.ts", "--grep", "worker-to-UI and cross-window realtime"]
        )
        if stage_c:
            selection = ["owner-operator-realtime.spec.ts"]
        if stage_b_legacy:
            selection = ["inbox-acceptance-live.spec.ts", "inbox-acceptance-round3.spec.ts",
                         "inbox-attachment-link.spec.ts"]
        self.browser = subprocess.Popen(
            ["npm", "run", "test:e2e:live:certify", "--", *selection, "--trace", "off",
             "--output", str(self.directory / "playwright")],
            env=app_env, cwd=ROOT / "web", start_new_session=True,
        )
        if self.browser.wait(timeout=240):
            raise RuntimeError("Strict Playwright transport smoke failed")
        result = "real Realtime delivery"
        if stage_b:
            result = "Stage B live workflows"
        if stage_c:
            result = "Stage C Realtime and compliance worker workflows"
        if stage_b_legacy:
            result = "legacy Inbox and attachment workflows"
        print(f"Verified exact FastAPI and PostgREST binding and {result}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stage-c", action="store_true", help="Run distinct-user Realtime and compliance worker certification.")
    mode.add_argument("--stage-b", action="store_true", help="Run the live owner-operator browser certification.")
    mode.add_argument("--stage-b-legacy", action="store_true", help="Run live Inbox and attachment regression in the legacy profile.")
    mode.add_argument("--stage-b-db", action="store_true", help="Run PostgreSQL owner-operator checks in a separate stack.")
    mode.add_argument("--fail-after-db", action="store_true",
                        help="Exercise cleanup after a controlled startup failure.")
    args = parser.parse_args()
    for directory in (ROOT, ROOT / "web"):
        if any(p.is_file() and p.name != ".env.example" for p in directory.glob(".env*")):
            parser.error(f"Remove local dotenv files from the certification checkout: {directory}")
    if any((directory / ".streamlit" / "secrets.toml").exists() for directory in (ROOT, Path.home())):
        parser.error("Use a certification workstation without local or user-level Streamlit secrets.")
    env = {key: os.environ[key] for key in ("PATH", "LANG", "PLAYWRIGHT_BROWSERS_PATH", "npm_config_cache")
           if key in os.environ}
    env.update(CI="1", PYTHON_DOTENV_DISABLED="1")

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        directory = None
        try:
            with tempfile.TemporaryDirectory(prefix="ct-cert-") as directory:
                stack = Stack(Path(directory), env)
                try:
                    stack.exercise(args.fail_after_db, stage_b=args.stage_b, stage_b_db=args.stage_b_db,
                                   stage_b_legacy=args.stage_b_legacy, stage_c=args.stage_c)
                finally:
                    stack.close()
        finally:
            if directory is not None:
                if Path(directory).exists():
                    raise RuntimeError("Temporary certification directory still exists")
                print("Cleanup verified: temporary directory and run credentials removed", flush=True)
    except subprocess.CalledProcessError as exc:
        print(f"Certification command failed ({Path(exc.cmd[0]).name}, exit {exc.returncode})", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("Certification command timed out", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, OSError, RuntimeError) as exc:
        print(f"Certification stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
