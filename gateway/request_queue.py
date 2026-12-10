"""Round-robin admission between clients, FIFO within each client's backlog.

Tickets cover admission only, not execution. A running response is never preempted.
Keep only ephemeral client hashes and tickets, never request bodies or credentials.
"""

from collections import OrderedDict, deque
import threading

_CONDITION = threading.Condition()
_GROUPS = {}


class Ticket:
    def __init__(self, group, client):
        self.group, self.client = group, client
        self.closed = False
        with _CONDITION:
            clients = _GROUPS.setdefault(group, OrderedDict())
            clients.setdefault(client, deque()).append(self)
            _CONDITION.notify_all()

    def ready(self):
        with _CONDITION:
            clients = _GROUPS.get(self.group, {})
            return bool(clients) and next(iter(clients.values()))[0] is self

    def wait(self):
        with _CONDITION:
            _CONDITION.wait(.1)

    def close(self, *, admitted=False):
        with _CONDITION:
            if self.closed:
                return
            self.closed = True
            clients = _GROUPS[self.group]
            pending = clients[self.client]
            pending.remove(self)
            if not pending:
                del clients[self.client]
            elif admitted:
                clients.move_to_end(self.client)
            if not clients:
                del _GROUPS[self.group]
            _CONDITION.notify_all()


def snapshot():
    with _CONDITION:
        return [{'resource_group': group, 'queued_requests': sum(map(len, clients.values())),
                 'queued_clients': len(clients)} for group, clients in _GROUPS.items()]
