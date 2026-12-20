"""Read-only selectors for Ansible deployment contracts.

Order and nested blocks matter; labels and YAML formatting do not.
These helpers do not simulate Ansible. Real systemd, writer and recovery
behavior remains covered by the isolated integration jobs.
"""
from pathlib import Path

import yaml


def read_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def walk_tasks(tasks):
    """Yield tasks recursively, preserving block/rescue/always boundaries."""
    for task in tasks:
        yield task
        for branch in ("block", "rescue", "always"):
            yield from walk_tasks(task.get(branch, []))


def task_index(tasks, predicate):
    indexes = [i for i, task in enumerate(tasks) if predicate(task)]
    assert len(indexes) == 1, f"expected one matching task, got {indexes}"
    return indexes[0]


def one_task(tasks, predicate):
    return tasks[task_index(tasks, predicate)]


def action(task, module):
    return task.get("ansible.builtin." + module, {})


def argv(task):
    command = action(task, "command")
    return command.get("argv", []) if isinstance(command, dict) else []


def conditions(task):
    value = task.get("when", [])
    return [value] if isinstance(value, str) else value


def role(task, name, tasks_from="main"):
    spec = action(task, "include_role")
    return spec.get("name") == name and spec.get("tasks_from", "main") == tasks_from


def task_file(task, path):
    return any(action(task, module) == path
               for module in ("include_tasks", "import_tasks"))
