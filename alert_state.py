"""Encrypted durable state in a separate GitHub branch, with CAS updates."""
import base64
import copy
import hashlib
import json
import math
import os
import pathlib

from cryptography.fernet import Fernet, InvalidToken
from turtle_market import APIError, request

BRANCH = "turtle-alert-state"


def fresh_state():
    return {"version": 2, "offset": 0, "positions": {}, "signals": {}, "levels": {}, "outbox": []}


def validate_state(state):
    if not isinstance(state, dict) or state.get("version", 1) not in (1, 2):
        raise RuntimeError("Unsupported state. Recover the existing state; do not reset it.")
    for name in ("positions", "signals"):
        if not isinstance(state.get(name), dict):
            raise RuntimeError("Invalid stored state; refusing to reset positions.")
    if not isinstance(state.get("offset"), int) or state["offset"] < 0:
        raise RuntimeError("Invalid Telegram offset")
    for pos in state["positions"].values():
        if (not isinstance(pos, dict) or any(not isinstance(pos.get(k), (float, int))
                or not math.isfinite(pos[k]) for k in ("entry", "initial", "stop"))
                or pos["entry"] <= 0 or pos["stop"] < pos["initial"]):
            raise RuntimeError("Invalid stored position; manual recovery required.")
    state.setdefault("levels", {})
    state.setdefault("outbox", [])
    if not isinstance(state["levels"], dict) or not isinstance(state["outbox"], list):
        raise RuntimeError("Invalid stored analysis/outbox")
    state["version"] = 2
    return state


class StateStore:
    def __init__(self, token, owner, repository, github_token):
        key = os.environ.get("STATE_ENCRYPTION_KEY")
        self.cipher = Fernet(key.encode() if key else base64.urlsafe_b64encode(
            hashlib.sha256(("turtle-state-v1:" + token).encode()).digest()))
        self.owner = owner
        self.api_root = f"https://api.github.com/repos/{repository}"
        self.headers = {"Authorization": "Bearer " + github_token}
        self.sha = None
        self.branch_exists = False
        self.previous = None

    def api(self, path, payload=None, method=None):
        return request(self.api_root + path, payload, method=method, headers=self.headers, service="GitHub state")

    def decrypt(self, raw):
        try:
            state = validate_state(json.loads(self.cipher.decrypt(raw)))
        except (InvalidToken, ValueError, TypeError):
            raise RuntimeError("State cannot be decrypted. Restore the previous token/key; positions were NOT reset.") from None
        if state.get("owner", self.owner) != self.owner:
            raise RuntimeError("Saved owner differs from TELEGRAM_CHAT_ID. No messages sent.")
        state["owner"] = self.owner
        return state

    def load(self, initialize=False, legacy_path=".alert-cache/state.enc"):
        try:
            self.api(f"/git/ref/heads/{BRANCH}")
            self.branch_exists = True
        except APIError as error:
            if error.status != 404:
                raise
        if self.branch_exists:
            try:
                result = self.api(f"/contents/state.enc?ref={BRANCH}")
            except APIError as error:
                if error.status == 404:
                    raise RuntimeError("State branch exists but state.enc is missing. Recovery required.") from None
                raise
            self.sha = result["sha"]
            state = self.decrypt(base64.b64decode(result["content"]))
        elif pathlib.Path(legacy_path).exists():
            state = self.decrypt(pathlib.Path(legacy_path).read_bytes())
            print("Migrating existing encrypted cache; preserving positions and offsets.")
        elif initialize:
            state = fresh_state()
            state["owner"] = self.owner
        else:
            raise RuntimeError("No saved state. First start only: Run workflow with initialize checked. Never reset to bypass recovery.")
        self.previous = copy.deepcopy(state) if self.sha else None
        return state

    def save(self, state):
        validate_state(state)
        if self.previous == state:
            return
        encrypted = self.cipher.encrypt(json.dumps(state, ensure_ascii=False, allow_nan=False).encode())
        if not self.branch_exists:
            # Publish a complete initial state atomically, using an orphan branch.
            blob = self.api("/git/blobs", {"content": base64.b64encode(encrypted).decode(), "encoding": "base64"})
            tree = self.api("/git/trees", {"tree": [{"path": "state.enc", "mode": "100644", "type": "blob", "sha": blob["sha"]}]})
            commit = self.api("/git/commits", {"message": "Initialize encrypted Turtle state", "tree": tree["sha"], "parents": []})
            self.api("/git/refs", {"ref": "refs/heads/" + BRANCH, "sha": commit["sha"]})
            self.branch_exists = True
            self.sha = blob["sha"]
        else:
            result = self.api("/contents/state.enc", {
                "message": "Save encrypted Turtle state", "branch": BRANCH,
                "content": base64.b64encode(encrypted).decode(), "sha": self.sha}, method="PUT")
            self.sha = result["content"]["sha"]
        self.previous = copy.deepcopy(state)
