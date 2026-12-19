"""Environment and process configuration.

Factory secrets must never reach an app process.  If either is present the app
exits before it opens a socket or prints BIND=/PORT=.
"""

import os
import secrets


class EnvError(Exception):
    pass


class FactorySecretError(EnvError):
    pass


FACTORY_SECRETS = ("FACTORY_TOKEN", "REGISTRATION_SECRET")


class Config(object):
    def __init__(self, app_token, world_url=None, bind="127.0.0.1", port=8000,
                 state_path=".counter-state.sqlite", deadline=60.0,
                 retry_budget=None, environ=None):
        self.app_token = app_token
        self.world_url = world_url
        self.bind = bind
        self.port = int(port)
        self.state_path = state_path
        self.deadline = float(deadline)
        if retry_budget is None:
            retry_budget = max(0.5, self.deadline * 0.5)
        self.retry_budget = float(retry_budget)
        self.environ = environ or {}

    def __repr__(self):
        return ("Config(bind=%r, port=%r, world_url=%r, state_path=%r)"
                % (self.bind, self.port, self.world_url, self.state_path))


def factory_secret_present(environ=None):
    environ = os.environ if environ is None else environ
    for name in FACTORY_SECRETS:
        if environ.get(name):
            return name
    return None


def load(environ=None):
    environ = os.environ if environ is None else environ
    secret = factory_secret_present(environ)
    if secret:
        raise FactorySecretError("%s must not be present in the app process" % secret)

    app_token = environ.get("APP_TOKEN")
    if not app_token:
        # A token is part of the contract.  Refusing here is safer than listening
        # without authentication.
        raise EnvError("APP_TOKEN is required")

    bind = environ.get("BIND") or "127.0.0.1"
    # Loopback only.  The harness refuses any other bind, BIND set or not.
    if bind not in ("127.0.0.1", "localhost", "::1"):
        bind = "127.0.0.1"
    if bind == "localhost":
        bind = "127.0.0.1"

    try:
        port = int(environ.get("PORT", "8000"))
    except (TypeError, ValueError):
        port = 8000

    try:
        deadline = float(environ.get("DELIVERY_DEADLINE", "60"))
    except (TypeError, ValueError):
        deadline = 60.0
    try:
        retry_budget = float(environ.get("RETRY_BUDGET_SECONDS", deadline * 0.5))
    except (TypeError, ValueError):
        retry_budget = deadline * 0.5

    state_path = environ.get("STATE_PATH") or environ.get("DB_PATH") or ".counter-state.sqlite"
    world_url = environ.get("WORLD_MCP_URL") or environ.get("WORLD_URL")
    return Config(app_token=app_token, world_url=world_url, bind=bind, port=port,
                  state_path=state_path, deadline=deadline, retry_budget=retry_budget,
                  environ=dict(environ))


def random_token():
    return secrets.token_urlsafe(24)
