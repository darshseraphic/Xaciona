"""A local Docker CLI fixture. It never invokes Docker."""
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["FAKE_ROOT"])
state_file = root / "docker-state.json"
state = json.loads(state_file.read_text()) if state_file.exists() else {"volumes": {}, "containers": {}}
args = sys.argv[1:]
with (root / "docker-calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
keys = ("postgres-data", "xaciona-data", "admin-secret", "migrator-secret",
        "app-secret", "server-tls", "ca-public")
mounts = {
    "initialize-secrets": {"admin-secret": "/state/admin", "migrator-secret": "/state/migrator",
        "app-secret": "/state/app", "server-tls": "/state/tls", "ca-public": "/state/ca",
        "postgres-data": "/state/postgres-data", "xaciona-data": "/app/data"},
    "db": {"postgres-data": "/var/lib/postgresql", "admin-secret": "/run/admin", "server-tls": "/run/tls"},
    "migrate": {"xaciona-data": "/app/data", "admin-secret": "/run/admin",
        "migrator-secret": "/run/migrator", "app-secret": "/run/app-secret", "ca-public": "/run/ca"},
    "xaciona": {"xaciona-data": "/app/data", "app-secret": "/run/app-secret", "ca-public": "/run/ca"},
}


def save():
    state_file.write_text(json.dumps(state), encoding="utf-8")


if args[0] == "info" or args[:2] == ["compose", "version"]:
    sys.exit(0)
if args[0] == "compose":
    project = args[2] if args[1:2] == ["-p"] else (
        os.environ.get("COMPOSE_PROJECT_NAME") or os.environ.get("XACIONA_PROJECT_NAME") or "xaciona")
    if "config" in args:
        if os.environ.get("FAKE_BAD_MOUNT"):
            mounts["xaciona"]["legacy"] = "/app/data"
        env = {"XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_HOST": "db",
               "XACIONA_DB_SSL_MODE": "verify-full", "XACIONA_DB_SSL_ROOT_CERT": "/run/ca/ca.crt",
               "XACIONACHAT_DATA": "/app/data", "XACIONA_POSTGRES_DATA": "/app/data"}
        services = {name: {"volumes": [{"type": "volume", "source": k, "target": v}
                                      for k, v in mapping.items()], "environment": env}
                    for name, mapping in mounts.items()}
        for name, service in services.items():
            for mount in service["volumes"]:
                key = mount["source"]
                if ((name == "initialize-secrets" and key in ("postgres-data", "xaciona-data")) or
                    (name in ("xaciona", "migrate", "db") and key not in ("postgres-data", "xaciona-data"))):
                    mount["read_only"] = True
        services["db"]["volumes"].append({"type": "bind", "source": str(root / "deployment/pg_hba.conf"),
            "target": "/etc/xaciona/pg_hba.conf", "read_only": True})
        print(json.dumps({"name": project, "volumes": {k: {"name": project + "_" + k} for k in keys},
                          "services": services}))
    elif "up" in args:
        for key in keys:
            state["volumes"].setdefault(project + "_" + key, {"project": project, "key": key, "created": "fixture-1"})
        state["containers"][project + "-db-1"] = {"project": project, "root": str(root)}
        save()
        sys.exit(1 if os.environ.get("FAKE_UP_FAIL") else 0)
    else:
        sys.exit(2)
elif args[:2] == ["volume", "ls"]:
    print("\n".join(state["volumes"]))
elif args[:2] == ["volume", "inspect"]:
    for name in args[4:]:
        v = state["volumes"][name]
        labels = {"com.docker.compose.project": v["project"], "com.docker.compose.volume": v["key"]}
        print(name + "###" + json.dumps(labels) + "###" + v["created"])
elif args[0] == "ps":
    project = next(a.split("=", 2)[2] for a in args if a.startswith("label="))
    print("\n".join(k for k, v in state["containers"].items() if v["project"] == project))
elif args[0] == "inspect":
    c = state["containers"][args[-1]]
    print(json.dumps({"com.docker.compose.project.working_dir": c["root"]}))
else:
    sys.exit(2)
