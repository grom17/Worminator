import unittest

import postgres


class FakeAcquireContext:
    def __init__(self, conn, enter_error=None):
        self.conn = conn
        self.enter_error = enter_error

    async def __aenter__(self):
        if self.enter_error:
            raise self.enter_error
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakePool:
    def __init__(self, conn, enter_error=None):
        self.conn = conn
        self.enter_error = enter_error

    def acquire(self):
        return FakeAcquireContext(self.conn, self.enter_error)


class FakeTransaction:
    def __init__(self):
        self.entered = False
        self.exited = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.exited = True
        return False


class FakeConnection:
    def __init__(self):
        self.fetch_rows = []
        self.fetchrow_result = None
        self.executed = []
        self.executemany_calls = []
        self.transaction_context = FakeTransaction()

    async def fetch(self, query):
        self.executed.append(("fetch", query))
        return self.fetch_rows

    async def fetchrow(self, query, *args):
        self.executed.append(("fetchrow", query, args))
        return self.fetchrow_result

    async def execute(self, query, *args):
        self.executed.append(("execute", query, args))

    async def executemany(self, query, values):
        self.executemany_calls.append((query, values))

    def transaction(self):
        return self.transaction_context


class PostgresTests(unittest.IsolatedAsyncioTestCase):
    async def test_getConn_whenWrappedFunctionRaises_ShouldReraiseException(self):
        expected_error = RuntimeError("database failure")

        @postgres.get_conn
        async def failing_query(conn):
            raise expected_error

        with self.assertRaisesRegex(RuntimeError, "database failure"):
            await failing_query(FakePool(FakeConnection()))

    async def test_getAllTickets_whenRowsExist_ShouldReturnUserTicketMapping(self):
        conn = FakeConnection()
        conn.fetch_rows = [
            {"user_id": 1, "ticket_count": 4},
            {"user_id": 2, "ticket_count": 0},
        ]

        tickets = await postgres.get_all_tickets(FakePool(conn))

        self.assertEqual(tickets, {1: 4, 2: 0})

    async def test_getUserTickets_whenUserMissing_ShouldReturnZero(self):
        conn = FakeConnection()
        conn.fetchrow_result = None

        tickets = await postgres.get_user_tickets(FakePool(conn), 1)

        self.assertEqual(tickets, 0)

    async def test_resolveRaffleTickets_whenWinnerAndUsersToCredit_ShouldExecuteInSingleTransaction(self):
        conn = FakeConnection()

        await postgres.resolve_raffle_tickets(
            FakePool(conn),
            (1, "alice"),
            [(2, "bob"), (3, "cora")],
            2,
        )

        self.assertTrue(conn.transaction_context.entered)
        self.assertTrue(conn.transaction_context.exited)
        self.assertEqual(len(conn.executed), 1)
        operation, query, args = conn.executed[0]
        self.assertEqual(operation, "execute")
        self.assertIn("times_coached = users.times_coached + 1", query)
        self.assertEqual(args, (1, "alice"))
        self.assertEqual(len(conn.executemany_calls), 1)
        _, values = conn.executemany_calls[0]
        self.assertEqual(values, [(2, "bob", 2), (3, "cora", 2)])

    async def test_resolveRaffleTickets_whenNoWinner_ShouldOnlyCreditParticipants(self):
        conn = FakeConnection()

        await postgres.resolve_raffle_tickets(
            FakePool(conn),
            None,
            [(2, "bob")],
            3,
        )

        self.assertEqual(conn.executed, [])
        self.assertEqual(len(conn.executemany_calls), 1)
        _, values = conn.executemany_calls[0]
        self.assertEqual(values, [(2, "bob", 3)])
