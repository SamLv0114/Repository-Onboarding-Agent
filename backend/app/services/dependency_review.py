"""Compare exact Python pins and locate likely source usage without importing the project."""

import ast
import re
from collections.abc import Callable

from app.models.dependencies import DependencyReview

_PIN = re.compile(
    r"([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*==\s*([0-9][0-9a-zA-Z.!+_-]*)"
)


def package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.lower())


def exact_pins(lines: list[str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    ambiguous: set[str] = set()
    for line in lines:
        match = _PIN.fullmatch(line.split("#", 1)[0].strip())
        if match:
            name, version = match.groups()
            package = package_name(name)
            if package in pins and pins[package] != version:
                ambiguous.add(package)
            pins[package] = version
    return {name: version for name, version in pins.items() if name not in ambiguous}


def importing_paths(
    packages: set[str], paths: set[str], read_lines: Callable[[str], list[str]]
) -> dict[str, set[str]]:
    by_package = {package: set() for package in packages}
    python_paths = sorted(path for path in paths if path.endswith(".py"))
    # A top-level local module can shadow a distribution with the same name.
    local_modules = {
        package_name(path.removeprefix("src/").split("/", 1)[0].removesuffix(".py"))
        for path in python_paths
    }
    candidates = packages - local_modules
    if not candidates:
        return by_package
    for path in python_paths:
        try:
            syntax = ast.parse("\n".join(read_lines(path)))
        except (SyntaxError, UnicodeError, ValueError, RecursionError):
            continue
        imports = set()
        for node in ast.walk(syntax):
            if isinstance(node, ast.Import):
                imports.update(item.name.split(".", 1)[0] for item in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imports.add(node.module.split(".", 1)[0])
        for name in {package_name(value) for value in imports} & candidates:
            by_package[name].add(path)
    return by_package


def review_dependencies(
    old_pins: dict[str, str],
    new_pins: dict[str, str],
    target_paths: set[str],
    read_target: Callable[[str], list[str]],
    previous_reviews: list[DependencyReview],
) -> tuple[list[DependencyReview], list[DependencyReview]]:
    changed = {
        name
        for name in old_pins.keys() | new_pins.keys()
        if old_pins.get(name) != new_pins.get(name)
    }
    previous = {review.package: review for review in previous_reviews}
    paths = importing_paths(changed | previous.keys(), target_paths, read_target)
    reviews = []
    for package, importers in paths.items():
        old_version = old_pins.get(package)
        if package not in changed:
            old_version = previous[package].previous_version
        reviews.append(
            DependencyReview(
                package=package,
                previous_version=old_version,
                current_version=new_pins.get(package),
                importing_paths=sorted(importers),
                affected_paths=sorted(importers),
            )
        )
    reviews.sort(key=lambda review: review.package)
    return [review for review in reviews if review.package in changed], reviews
