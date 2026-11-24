"""Token sources (#231): a Kubernetes login exchanges the pod's ServiceAccount token for
an OpenBao token, renews it before it expires, re-reads the rotated ServiceAccount token,
and logs in again after a 403; static tokens for development."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_openbao import (
    KubernetesLogin,
    OpenBaoAuthError,
    StaticToken,
    current,
    renew,
    token_source,
)


class FakeOpenBao:
    def __init__(self, lease=3600, role="gateway"):
        self.logins, self.lease, self.role = [], lease, role
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/v1/auth/kubernetes/login" or body["role"] != outer.role:
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b'{"errors":["permission denied"]}')
                    return
                outer.logins.append(body["jwt"])
                token = f"hvs.token-{len(outer.logins)}"
                answer = {"auth": {"client_token": token, "lease_duration": outer.lease}}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def bao():
    fake = FakeOpenBao()
    yield fake
    fake.server.shutdown()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_a_login_is_kept_until_shortly_before_it_expires(bao, tmp_path):
    jwt = tmp_path / "token"
    jwt.write_text("sa-jwt-1\n")
    clock = Clock()
    login = KubernetesLogin(bao.url, "gateway", jwt_path=str(jwt), clock=clock)
    assert login() == "hvs.token-1" and bao.logins == ["sa-jwt-1"]
    clock.now += 3000
    assert login() == "hvs.token-1"  # still valid: no new login
    jwt.write_text("sa-jwt-2")  # the kubelet rotated it
    clock.now += 600 - 30  # inside the last minute of the hour
    assert login() == "hvs.token-2" and bao.logins == ["sa-jwt-1", "sa-jwt-2"]
    login.invalidate()  # a 403 from OpenBao: log in again
    assert login() == "hvs.token-3"
    assert "token" not in repr(login)


def test_a_short_lease_renews_a_tenth_early(bao, tmp_path):
    bao.lease = 100
    (tmp_path / "t").write_text("jwt")
    clock = Clock()
    login = KubernetesLogin(bao.url, "gateway", jwt_path=str(tmp_path / "t"), clock=clock)
    login()
    clock.now += 89
    login()
    assert login.logins == 1
    clock.now += 2  # past 90 s of 100
    login()
    assert login.logins == 2


def test_a_refused_login_says_why_without_the_token(bao, tmp_path):
    (tmp_path / "t").write_text("secret-sa-jwt")
    login = KubernetesLogin(bao.url, "someone-else", jwt_path=str(tmp_path / "t"))
    with pytest.raises(OpenBaoAuthError, match="refused the login as role 'someone-else'") as e:
        login()
    assert "secret-sa-jwt" not in str(e.value)
    missing = KubernetesLogin(bao.url, "gateway", jwt_path=str(tmp_path / "nope"))
    with pytest.raises(OpenBaoAuthError, match="no ServiceAccount token"):
        missing()


def test_the_environment_chooses(tmp_path):
    (tmp_path / "token").write_text("from-file\n")
    k8s = token_source({"OPENBAO_ADDR": "http://bao:8200", "OPENBAO_K8S_ROLE": "worker",
                        "OPENBAO_TOKEN": "ignored"})  # fmt: skip
    assert isinstance(k8s, KubernetesLogin) and k8s.role == "worker"
    assert k8s.mount == "kubernetes" and k8s.jwt_path == "/var/run/secrets/openbao/token"
    from_file = token_source({"OPENBAO_TOKEN_FILE": str(tmp_path / "token"),
                              "OPENBAO_TOKEN": "ignored"})  # fmt: skip
    assert current(from_file) == "from-file"
    (tmp_path / "token").write_text("re-issued")  # the setup ran again
    assert current(from_file) == "from-file"  # kept until OpenBao refuses it...
    assert renew(from_file) and current(from_file) == "re-issued"  # ...then read again
    assert not renew("plain") and not renew(StaticToken("dev"))
    assert current(token_source({"OPENBAO_TOKEN": "dev"})) == "dev"
    assert token_source({}) is None
    with pytest.raises(ValueError, match="OPENBAO_ADDR"):
        token_source({"OPENBAO_K8S_ROLE": "x"})
    assert current("plain") == "plain"
    assert "dev" not in repr(StaticToken("dev"))
