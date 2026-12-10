#! /usr/bin/env python3
"""
Say what the servers of a stack are doing, as the cloud sees them.

A spawn that gives up on a server only says that it waited for too long.
Whether the server is still being built, and at which step, or whether the
cloud gave up on it, is what tells a slow cloud from a broken one. It is also
what a ticket to the cloud asks for.

Every server tagged with the stack is reported, the ones the stack never
learned of included. Nothing is touched.

NOTE: OpenStack only, the cloud this has been seen on.
"""

import argparse
import sys
from datetime import UTC, datetime

import openstack
import openstack.exceptions

import stack
import step_summary

INSTANCE_TYPE = "openstack:compute/instance:Instance"
OPENSTACK = "openstack"
ACTIVE = "ACTIVE"


def __main__() -> int:
    """Report every server of the stack, and dwell on those that are not up."""
    args = _parse_args()
    workspace, stack_name = stack.open_stack(args.stack)

    provider = workspace.get_config(stack_name, "provider").value
    if provider != OPENSTACK:
        print(f"Nothing to do, {stack_name} is spawned on {provider}")
        return 0

    resources = workspace.export_stack(stack_name).deployment.get("resources", [])
    known = {r["id"] for r in resources if r.get("type") == INSTANCE_TYPE and r.get("id")}
    cloud = openstack.connect()

    # NOTE: A server carries the short name of its stack, whatever form the
    # stack was named in here
    tag = stack_name.rsplit("/", 1)[-1]
    servers = [s for s in cloud.compute.servers() if (s.metadata or {}).get("stack") == tag]

    print(f"{len(servers)} server(s) of {stack_name}:")
    not_up = []
    for server in sorted(servers, key=lambda s: s.name or s.id):
        line = _describe(server, known)
        print(f"\t{line}")
        if server.status != ACTIVE:
            not_up.append(line)
            for detail in _history(cloud, server):
                print(f"\t\t{detail}")

    for server_id in sorted(known - {s.id for s in servers}):
        print(f"\t{server_id} in the stack, gone from the cloud")

    if not_up:
        step_summary.write(f"Servers of `{stack_name}` not up", not_up)

    return 0


def _describe(server: openstack.compute.v2.server.Server, known: set[str]) -> str:
    """Put what the cloud says of a server on a single line."""
    state = f"{server.status} ({server.vm_state}/{server.task_state or '-'})"
    held = "in the stack" if server.id in known else "not in the stack"

    return f"{server.name} {server.id} {state}, created {_age(server.created_at)} ago, {held}"


def _history(
    cloud: openstack.connection.Connection,
    server: openstack.compute.v2.server.Server,
) -> list[str]:
    """
    Say why a server is not up: its fault, and what the cloud did with it.

    NOTE: The request id of an action is what the cloud's support asks for.
    """
    lines = []
    if server.fault:
        fault = server.fault
        lines.append(f"fault {fault.get('code')} at {fault.get('created')}: {fault.get('message')}")

    try:
        for action in cloud.compute.server_actions(server):
            message = f": {action.message}" if action.message else ""
            request = f"request {action.request_id}{message}"
            lines.append(f"{action.action} at {action.start_time}, {request}")
            lines.extend(_events(cloud, server, action))
    except openstack.exceptions.SDKException as err:
        lines.append(f"actions unreadable: {err}")

    return lines


def _events(
    cloud: openstack.connection.Connection,
    server: openstack.compute.v2.server.Server,
    action: openstack.compute.v2.server_action.ServerAction,
) -> list[str]:
    """
    Say which steps an action went through, and which one it is stuck at.

    NOTE: Read apart from the action, since the cloud may keep them from a
    project. A refusal then costs the steps, never the actions after it.
    """
    try:
        detail = cloud.compute.get_server_action(action.request_id, server)
    except openstack.exceptions.SDKException as err:
        return [f"\tevents unreadable: {err}"]

    return [
        f"\t{event.event} from {event.start_time} to {event.finish_time or 'not finished'}: "
        f"{event.result or '-'}"
        for event in (detail.events if detail else None) or []
    ]


def _age(created_at: str | None) -> str:
    """Say how long ago a server was asked for, in minutes."""
    if not created_at:
        return "?"

    elapsed = datetime.now(tz=UTC) - datetime.fromisoformat(created_at)
    return f"{elapsed.total_seconds() // 60:.0f}m"


def _parse_args() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--stack", default=None, help="stack to report on (default: current)")

    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(__main__())
