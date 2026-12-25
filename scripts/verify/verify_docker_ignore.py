#!/usr/bin/env python3
"""Verify that .dockerignore keeps secrets and people's data out of the Docker image, and leaves everything else in.

The Dockerfile copies the whole folder ("COPY . /app"), so on the server the image would also hold .env and any local
database or backup lying there. The container doesn't need them: docker-compose.yml gives it .env's settings (env_file)
and mounts the server's own instance/ folder. This needs no Docker: it reads the files and applies Docker's rules for
.dockerignore to a list of names.

Usage:  python scripts/verify/verify_docker_ignore.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import os, re, subprocess, sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
os.chdir(REPO)
_failures = []

# Names that hold secrets or people's data, some of them only on the server or after a script has run
KEEP_OUT = [".env", ".env.save", ".env.backup", ".env.swp", "socket/.env", "runner/.env.old",
            "instance/volumes/user_management.db", "instance/volumes/user_management.db-wal", "instance/volumes/other.db",
            "instance/backup/users.json", "instance/backups/dump.sql", "instance/data.json", "instance/data.json.1.bak",
            "user_management_old.db", "scripts/user_management.db", "venv/bin/python", "api/__pycache__/user.cpython-312.pyc",
            "server.log", "scripts/run.log"]


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def pattern(rule):
    """One .dockerignore line as a regular expression: * and ? stay inside a folder, ** is any number of folders, and a
    rule for a folder is one for everything in it."""
    out, i, rule = "", 0, rule.strip("/")
    while i < len(rule):
        if rule.startswith("**/", i):
            out, i = out + r"(?:[^/]+/)*", i + 3
        elif rule.startswith("**", i):
            out, i = out + r".*", i + 2
        else:
            out, i = out + {"*": r"[^/]*", "?": r"[^/]"}.get(rule[i], re.escape(rule[i])), i + 1
    return re.compile(rf"{out}(?:/.*)?\Z")


def left_out(name, rules):
    """The last rule that fits decides, and one that starts with ! lets the name in again."""
    out = False
    for rule in rules:
        if pattern(rule.lstrip("!")).match(name):
            out = not rule.startswith("!")
    return out


def main():
    check(".dockerignore exists next to the Dockerfile", os.path.exists(".dockerignore"))
    lines = read(".dockerignore").splitlines() if os.path.exists(".dockerignore") else []
    rules = [line.strip() for line in lines if line.strip() and not line.startswith("#")]

    # The rules above, tried on names whose answer is known
    check("this check reads the rules as Docker does",
          left_out("a/b/c.log", ["**/*.log"]) and left_out("c.log", ["**/*.log"]) and not left_out("a/c.log", ["*.log"])
          and left_out("a/b/c", ["a/"]) and not left_out("ab/c", ["a/"]) and not left_out("a/x", ["a/*", "!a/x"]))

    wrong = [name for name in KEEP_OUT if not left_out(name, rules)]
    check(f"secrets, databases, backups and local files stay out ({len(KEEP_OUT)} names)", not wrong, wrong)

    tracked = subprocess.run(["git", "ls-files", "-z"], capture_output=True, text=True).stdout.split("\0")[:-1]
    gone = [name for name in tracked if left_out(name, rules)]
    check(f"every file in the repo still goes into the image ({len(tracked)} files)", len(tracked) > 100 and not gone, gone[:5])

    docker = read("Dockerfile")
    needed = ["requirements.txt", "main.py", "model/user.py", "api/user.py", "instance/volumes/README.md"]
    check("so does what the Dockerfile names: requirements.txt, main, model, api and instance",
          "COPY . /app" in docker and all(name in tracked and not left_out(name, rules) for name in needed), needed)

    # What the container gets in their place
    web = read("docker-compose.yml").split("  web:")[1].split("\n  socketio:")[0]
    check("docker-compose.yml gives the container .env's settings", re.search(r"env_file:\s*\n\s*- \.env\b", web) is not None)
    check("and the server's own instance folder", "- ./instance:/app/instance" in web)
    code = "\n".join(read(name) for name in tracked if name.endswith(".py") and not name.startswith("scripts/verify/"))
    check("no code asks .env to win over those settings, or reads it another way",
          not re.search(r"load_dotenv\([^)\n]*override\s*=\s*True|dotenv_values\(|open\([^)\n]*\.env\b", code))

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
