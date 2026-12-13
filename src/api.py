"""Independent engine manifest for Variant types and ClassDB coverage reports."""

from collections import Counter
import json
from pathlib import Path
import subprocess
import tempfile

from project import Failure

ROUTES = {
    "instance": "native_batch call on a real receiver. Use service, new, context or a returned object.",
    "static": "native_batch static with class and method.",
    "lifecycle": "Use editor(action=restart), or call free on a detached object created by your batch or session.",
    "needs_editor": "Query and call with target=editor.",
    "callback": "Engine callback. Implement the override in a project script or addon, then trigger its lifecycle.",
    "restricted": "Direct invocation is restricted. Do not circumvent restrictions using script_task.",
    "not_reflected": "No ClassDB declaration in this runtime. Check the target/build before using a fallback.",
    "not_bound": "No callable binding in this target. Check the target or use a documented project adapter.",
    "builtin_callable": "Call on a Variant value, or use static if its signature is static.",
    "builtin_unavailable": "This build has no matching Variant Callable.",
    "utility": "native_batch utility with positional args.",
    "fallback": "If there is no native equivalent, use a revision-checked script_task.",
}


def page(items, args):
    start = args.get("offset", 0)
    end = start + args.get("limit", 100)
    return dict(items=items[start:end], total=len(items), next=end if end < len(items) else None)


class Manifest:
    """Load once per MCP process, from the exact selected Godot binary."""

    def __init__(self, binary):
        with tempfile.TemporaryDirectory(prefix="godot-api-") as directory:
            result = subprocess.run(
                [binary, "--headless", "--dump-extension-api"],
                cwd=directory,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
            )
            path = Path(directory) / "extension_api.json"
            if result.returncode or not path.is_file():
                raise Failure(
                    "MANIFEST", "Godot could not dump its extension API. Use an editor binary."
                )
            data = json.loads(path.read_bytes())
        self.version = data["header"]["version_full_name"]
        self.builtins = {c["name"]: c for c in data["builtin_classes"]}
        self.utilities = {f["name"]: f for f in data["utility_functions"]}
        self.globals = {
            "utilities": data["utility_functions"],
            "global_enums": data["global_enums"],
            "global_constants": data["global_constants"],
            "structures": data["native_structures"],
        }
        self.classes = {
            c["name"]: {m["name"]: m.get("is_virtual", False) for m in c.get("methods", [])}
            for c in data["classes"]
        }
        self.services = {item["name"] for item in data["singletons"]}
        self.constants = {}
        for owner, meta in [
            *self.builtins.items(),
            ("@GlobalScope", {"constants": data["global_constants"], "enums": data["global_enums"]}),
        ]:
            constants = {item["name"]: str(item["value"]) for item in meta.get("constants", [])}
            for enum in meta.get("enums", []):
                constants.update({item["name"]: str(item["value"]) for item in enum["values"]})
            self.constants[owner] = constants

    def query(self, a):
        section = a.get("section", "properties")
        kind = a.get("class")
        if section == "builtins":
            items = [{"name": k, "methods": len(c.get("methods", []))} for k, c in self.builtins.items()]
        elif section in self.globals:
            items = self.globals[section]
        elif kind in self.builtins:
            key = "members" if section == "properties" else section
            items = self.builtins[kind].get(key, [])
        else:
            raise Failure("ARGS", "Choose a builtin class or a global section")
        needle = a.get("filter", "").casefold()
        if needle:
            items = [item for item in items if needle in item.get("name", "").casefold()]
        return dict(version=self.version, **page(items, a))

    def prepare(self, ops):
        # Only engine-exported symbols can become a native constructor or utility.
        for op in ops:
            if op["op"] == "utility":
                method = self.utilities.get(op["method"])
                if method is None:
                    raise Failure("ARGS", "Expected a function listed by api(section=utilities)")
                count = len(op.get("args", []))
                declared = len(method.get("arguments", []))
                if not method["is_vararg"] and count != declared:
                    raise Failure("ARGS", f"Expected {declared} arguments to {op['method']}")
            elif op["op"] == "construct":
                kind = self.builtins.get(op["class"])
                count = len(op.get("args", []))
                if not kind or not any(
                    len(c.get("arguments", [])) == count for c in kind.get("constructors", [])
                ):
                    raise Failure("ARGS", "Unknown builtin constructor or wrong arity")
            elif op["op"] == "constant" and op["class"] in self.constants:
                # Only internal, engine-exported Variant literals. _literal is
                # excluded from the caller's schema and never comes from input.
                literal = self.constants[op["class"]].get(op["name"])
                if literal is None:
                    raise Failure("ARGS", "Unknown builtin or global constant")
                op["_literal"] = literal

    def probes(self):
        return {
            "builtins": {
                kind: [m["name"] for m in c.get("methods", [])] for kind, c in self.builtins.items()
            },
            "utilities": {name: len(m.get("arguments", [])) for name, m in self.utilities.items()},
        }

    def report(self, observed, a):
        """Counts refer to local declarations, not inherited aliases or successful executions."""
        classes = observed["classes"]
        services = set(observed["services"])
        public = {(k, n) for k, names in self.classes.items() for n in names}
        routes = {
            (kind, method): route
            for kind, c in classes.items()
            for route, names in c["routes"].items()
            for method in names
        }
        details = []
        with_details = a.get("details") or any(k in a for k in ("class", "route", "filter", "origin"))
        counts = Counter(routes.values())
        builtin_counts = Counter()
        for kind, name in sorted(public | routes.keys()) if with_details else ():
            exported = (kind, name) in public
            route = routes.get((kind, name))
            if route is None:
                route = "callback" if self.classes[kind][name] else "not_reflected"
            details.append(
                {
                    "class": kind,
                    "name": name,
                    "route": route,
                    "origin": (
                        "both"
                        if exported and (kind, name) in routes
                        else "manifest" if exported else "runtime"
                    ),
                }
            )
        for kind, b in observed["builtins"].items():
            for route, names in b.items():
                builtin_counts[route] += len(names)
                for name in names if with_details else ():
                    details.append(
                        {"class": kind, "name": name, "route": "builtin_" + route, "origin": "variant"}
                    )
        for name, route in observed["utilities"].items():
            details.append({"class": "@GlobalScope", "name": name, "route": route, "origin": "utility"})
        result = {
            "engine": observed["version"],
            "manifest": self.version,
            "target": a.get("target", "offline"),
            "runtime_classes": len(classes),
            "manifest_classes": len(self.classes),
            "constructible": sum(c["constructible"] for c in classes.values()),
            "runtime_members": observed["members"],
            "route_guide": ROUTES,
            "builtin_classes": len(self.builtins),
            "constructors": sum(len(c.get("constructors", [])) for c in self.builtins.values()),
            "operators": sum(len(c.get("operators", [])) for c in self.builtins.values()),
            "runtime_declarations": len(routes),
            "routes": counts,
            "manifest_declarations": len(public),
            "common": len(public & routes.keys()),
            "manifest_only": len(public - routes.keys()),
            "runtime_only": len(routes.keys() - public),
            "services": sorted(services),
            "missing_services": sorted(self.services - services),
            "builtin_methods": builtin_counts,
            "utilities": Counter(observed["utilities"].values()),
            "evidence": "Runtime reflection and route availability, not invocation of every method.",
        }
        if with_details:
            needle = a.get("filter", "").casefold()
            matches = [
                d
                for d in details
                if needle in d["name"].casefold()
                and all(a[k] == d[k] for k in ("class", "route", "origin") if k in a)
            ]
            result.update(page(matches, a))
        return result
