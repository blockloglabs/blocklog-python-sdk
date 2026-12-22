"""Compare Python SDK request sites with a backend OpenAPI document."""

import argparse
import ast
import json
import re
from pathlib import Path

SDK = Path(__file__).resolve().parents[1]


def shape(path: str) -> str:
    return re.sub(r"{[^}]+}", "{}", path)


def request_sites() -> set[tuple[str, str, str, str]]:
    sites = set()
    for source in (SDK / "src" / "blocklog").rglob("*.py"):
        tree = ast.parse(source.read_text())
        functions = [(source.stem, node) for node in tree.body]
        for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            functions.extend((f"{source.stem}.{cls.name}", method) for method in cls.body)
        for owner, node in functions:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            site = f"{owner}.{node.name}"
            mode = "async" if isinstance(node, ast.AsyncFunctionDef) else "sync"
            for request in ast.walk(node):
                if not isinstance(request, ast.Call) or not isinstance(request.func, ast.Attribute):
                    continue
                method_name = request.func.attr
                if method_name == "request" and len(request.args) >= 2:
                    method, path = request.args[:2]
                    if not isinstance(method, ast.Constant) or method.value not in {
                        "GET", "POST", "PATCH", "PUT", "DELETE", "HEAD",
                    }:
                        continue
                    method = method.value
                elif method_name in {"_get", "_post"} and request.args:
                    method, path = method_name[1:].upper(), request.args[0]
                else:
                    continue
                if isinstance(path, ast.JoinedStr):
                    path = "".join(
                        part.value if isinstance(part, ast.Constant) else "{}"
                        for part in path.values
                    )
                elif isinstance(path, ast.Constant) and isinstance(path.value, str):
                    path = path.value
                else:
                    continue
                if path.startswith("/"):
                    if not path.startswith("/api/v1/"):
                        path = f"/api/v1{path}"
                    sites.add((method, shape(path), site, mode))
    return sites


PLATFORM_TAGS = {"Admin", "Billing", "Contact", "Copilot", "Onboarding", "OAuth", "licenses"}


def operation_inventory(paths, sites) -> list[dict]:
    operations = []
    for path, methods in sorted(paths.items()):
        for method, operation in sorted(methods.items()):
            tags = operation.get("tags", [])
            clients = [
                (site, mode) for verb, route, site, mode in sorted(sites)
                if (verb, route) == (method.upper(), shape(path))
            ]
            applicability = "application_or_operator"
            if not clients and (
                set(tags).intersection(PLATFORM_TAGS)
                or path.startswith(("/api/v1/admin/", "/api/v1/metrics", "/api/v1/health/"))
            ):
                applicability = "platform_or_browser"
            operations.append({
                "method": method.upper(), "path": path, "operation_id": operation.get("operationId"),
                "tags": tags, "applicability": applicability,
                "sdk_modes": sorted({mode for _, mode in clients}),
                "sdk_sites": [site for site, _ in clients],
            })
    return operations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openapi", type=Path)
    parser.add_argument("--known-gaps", type=Path, default=SDK / "scripts" / "api_contract_gaps.json")
    parser.add_argument("--inventory", type=Path, help="Write reviewed operation applicability and SDK coverage")
    args = parser.parse_args()
    paths = json.loads(args.openapi.read_text())["paths"]
    routes = {
        (method.upper(), shape(path))
        for path, methods in paths.items()
        for method in methods
    }
    sites = request_sites()
    missing = {
        f"{method} {path}"
        for method, path, _, _ in sites
        if (method, path) not in routes
    }
    known = set(json.loads(args.known_gaps.read_text())) if args.known_gaps.exists() else set()
    for route in sorted(missing - known):
        print(f"Undocumented SDK route: {route}")
    for route in sorted(known - missing):
        print(f"Remove resolved exception: {route}")
    print(f"{len(sites)} static request sites, {len(routes)} backend pairs, {len(missing)} route gaps")
    if args.inventory:
        inventory = operation_inventory(paths, sites)
        applicable = [item for item in inventory if item["applicability"] == "application_or_operator"]
        covered = sum(bool(item["sdk_modes"]) for item in applicable)
        both = sum(len(item["sdk_modes"]) == 2 for item in applicable)
        print(f"{covered}/{len(applicable)} applicable operations covered, {both} with both client modes")
        args.inventory.write_text(json.dumps(inventory, indent=2) + "\n")
    return int(missing != known)


if __name__ == "__main__":
    raise SystemExit(main())
