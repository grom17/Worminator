import unittest
from unittest.mock import AsyncMock, patch

import raffle as raffle_module
from raffle import Raffle


class MessageRecorder:
    def __init__(self):
        self.messages = []

    async def __call__(self, message):
        self.messages.append(message)


class FakeBot:
    def __init__(self):
        self.winners = []
        self.pool = object()
        self.twitch = object()
        self.db_calls = []

    async def queue_db(self, func, *args):
        self.db_calls.append((func, args))
        return None


class FakeUser:
    def __init__(self, user_id=0, name="admin"):
        self.id = str(user_id)
        self.name = name


class FakeCommand:
    def __init__(self, user_id=0, name="admin", parameter=""):
        self.user = FakeUser(user_id, name)
        self.parameter = parameter
        self.replies = []

    async def reply(self, message):
        self.replies.append(message)


class RaffleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        raffle_module.raffle = None

    def tearDown(self):
        current = raffle_module.raffle
        if current and current.task:
            current.task.cancel()
        raffle_module.raffle = None

    async def test_enter_whenNoRaffleOpen_ShouldNotifyUser(self):
        raffle = Raffle()
        raffle.bot = FakeBot()
        messages = MessageRecorder()

        await raffle.enter(1, "alice", messages)

        self.assertEqual(messages.messages, ["alice, no raffle is open!"])
        self.assertEqual(raffle.users["Entries"], {})

    async def test_enter_whenUserAlreadyEntered_ShouldNotDuplicateEntry(self):
        raffle = Raffle()
        raffle.open = True
        raffle.bot = FakeBot()
        raffle.users["Entries"][1] = "alice"
        messages = MessageRecorder()

        await raffle.enter(1, "alice", messages)

        self.assertEqual(messages.messages, ["alice, you have already entered the raffle!"])
        self.assertEqual(raffle.users["Entries"], {1: "alice"})

    async def test_enter_whenUserAlreadyWon_ShouldSuggestClaimInstead(self):
        raffle = Raffle()
        raffle.open = True
        raffle.bot = FakeBot()
        raffle.bot.winners.append(1)
        messages = MessageRecorder()

        await raffle.enter(1, "alice", messages)

        self.assertEqual(messages.messages, ["alice, you have already WON a raffle this session, please !claim instead!"])
        self.assertEqual(raffle.users["Entries"], {})

    async def test_enter_whenUserHasClaimed_ShouldMoveUserToEntries(self):
        raffle = Raffle()
        raffle.open = True
        raffle.bot = FakeBot()
        raffle.users["Claims"][1] = "alice"
        messages = MessageRecorder()

        await raffle.enter(1, "alice", messages)

        self.assertEqual(raffle.users["Claims"], {})
        self.assertEqual(raffle.users["Entries"], {1: "alice"})
        self.assertEqual(messages.messages, ["alice, you have been moved into the raffle!"])

    async def test_claim_whenUserHasEntered_ShouldMoveUserToClaims(self):
        raffle = Raffle()
        raffle.open = True
        raffle.users["Entries"][1] = "alice"
        messages = MessageRecorder()

        await raffle.claim(1, "alice", messages)

        self.assertEqual(raffle.users["Entries"], {})
        self.assertEqual(raffle.users["Claims"], {1: "alice"})
        self.assertEqual(messages.messages, ["alice, you have claimed your ticket and have been removed from the raffle!"])

    async def test_claim_whenUserAlreadyClaimed_ShouldNotDuplicateClaim(self):
        raffle = Raffle()
        raffle.open = True
        raffle.users["Claims"][1] = "alice"
        messages = MessageRecorder()

        await raffle.claim(1, "alice", messages)

        self.assertEqual(raffle.users["Claims"], {1: "alice"})
        self.assertEqual(messages.messages, ["alice, you have already claimed your ticket!"])

    async def test_draw_whenTicketsLoaded_ShouldUseTicketCountsAsWeights(self):
        raffle = Raffle()
        raffle.users["Entries"] = {1: "alice", 2: "bob"}
        pool = object()

        with patch("raffle.postgres.get_all_tickets", new=AsyncMock(return_value={1: 5, 2: 1})), \
             patch("raffle.random.choices", return_value=[(1, "alice")]) as choices:
            winner = await raffle.draw(pool)

        self.assertEqual(winner, (1, "alice"))
        choices.assert_called_once_with([(1, "alice"), (2, "bob")], weights=[5, 1], k=1)

    async def test_close_whenNoEntries_ShouldCloseWithoutWinner(self):
        raffle = Raffle()
        raffle.open = True
        messages = MessageRecorder()

        await raffle.close(messages, object())

        self.assertFalse(raffle.open)
        self.assertIsNone(raffle.current_winner)
        self.assertEqual(messages.messages, ["No entries. Raffle closed."])

    async def test_redraw_whenNoActiveWinner_ShouldNotifyUser(self):
        raffle = Raffle()
        messages = MessageRecorder()

        await raffle.redraw(messages, object())

        self.assertEqual(messages.messages, ["No active winner to redraw."])

    async def test_redraw_whenNoEligibleEntriesRemain_ShouldMoveWinnerToRedrawnAndClearWinner(self):
        raffle = Raffle()
        raffle.current_winner = (1, "alice")
        raffle.users["Entries"] = {1: "alice"}
        messages = MessageRecorder()

        await raffle.redraw(messages, object())

        self.assertIsNone(raffle.current_winner)
        self.assertEqual(raffle.users["Entries"], {})
        self.assertEqual(raffle.users["Redrawn"], {1: "alice"})
        self.assertEqual(messages.messages, ["No eligible entries remaining to redraw from."])

    async def test_resolve_whenWinnerExists_ShouldResetWinnerAndCreditLosersClaimersAndRedrawn(self):
        raffle = Raffle(ticket_amt=2)
        raffle.bot = FakeBot()
        raffle.pool = object()
        raffle.current_winner = (1, "alice")
        raffle.users["Entries"] = {1: "alice", 2: "bob"}
        raffle.users["Claims"] = {3: "cora"}
        raffle.users["Redrawn"] = {4: "dan"}
        messages = MessageRecorder()

        await raffle.resolve(messages)

        self.assertEqual(raffle.bot.winners, [1])
        self.assertEqual(messages.messages, [])
        self.assertEqual(len(raffle.bot.db_calls), 1)
        func, args = raffle.bot.db_calls[0]
        self.assertIs(func, raffle_module.postgres.resolve_raffle_tickets)
        self.assertEqual(args, (raffle.pool, (1, "alice"), [(2, "bob"), (3, "cora"), (4, "dan")], 2))

    async def test_resolve_whenNoWinnerButParticipantsExist_ShouldCreditEveryone(self):
        raffle = Raffle(ticket_amt=3)
        raffle.bot = FakeBot()
        raffle.pool = object()
        raffle.users["Entries"] = {1: "alice"}
        raffle.users["Claims"] = {2: "bob"}
        raffle.users["Redrawn"] = {3: "cora"}
        messages = MessageRecorder()

        await raffle.resolve(messages)

        self.assertEqual(messages.messages, ["No winner, tickets awarded to all participants."])
        func, args = raffle.bot.db_calls[0]
        self.assertIs(func, raffle_module.postgres.resolve_raffle_tickets)
        self.assertEqual(args, (raffle.pool, None, [(1, "alice"), (2, "bob"), (3, "cora")], 3))

    async def test_resolve_whenNoWinnerAndNoParticipants_ShouldNotIssueTickets(self):
        raffle = Raffle()
        raffle.bot = FakeBot()
        raffle.pool = object()
        messages = MessageRecorder()

        await raffle.resolve(messages)

        self.assertEqual(messages.messages, ["No active winner and no entries. No tickets issued."])
        self.assertEqual(raffle.bot.db_calls, [])

    async def test_functionalRaffleFlow_whenEntryClaimDrawRedrawResolve_ShouldPersistExpectedTicketUpdates(self):
        raffle = Raffle(ticket_amt=1)
        raffle.open = True
        raffle.bot = FakeBot()
        raffle.pool = object()
        messages = MessageRecorder()

        await raffle.enter(1, "alice", messages)
        await raffle.enter(2, "bob", messages)
        await raffle.claim(2, "bob", messages)

        with patch.object(raffle, "draw", new=AsyncMock(return_value=(1, "alice"))):
            await raffle.close(messages, raffle.pool)

        await raffle.redraw(messages, raffle.pool)
        await raffle.resolve(messages)

        self.assertIsNone(raffle.current_winner)
        self.assertEqual(raffle.users["Redrawn"], {1: "alice"})
        func, args = raffle.bot.db_calls[0]
        self.assertIs(func, raffle_module.postgres.resolve_raffle_tickets)
        self.assertEqual(args, (raffle.pool, None, [(2, "bob"), (1, "alice")], 1))


class CommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        raffle_module.raffle = None

    def tearDown(self):
        current = raffle_module.raffle
        if current and current.task:
            current.task.cancel()
        raffle_module.raffle = None

    async def test_newRaffleCommand_whenExistingRaffleUnresolved_ShouldAskToResolveFirst(self):
        bot = FakeBot()
        raffle_module.raffle = Raffle()
        cmd = FakeCommand(parameter="10")
        commands = raffle_module.make_commands(bot)

        await commands["newraffle"](cmd)

        self.assertEqual(cmd.replies, ["Please resolve the current raffle first!"])

    async def test_newRaffleCommand_whenDurationInvalid_ShouldRejectInput(self):
        bot = FakeBot()
        cmd = FakeCommand(parameter="abc")
        commands = raffle_module.make_commands(bot)

        await commands["newraffle"](cmd)

        self.assertEqual(cmd.replies, ["Please input a valid duration (int)."])
        self.assertIsNone(raffle_module.raffle)

    async def test_addTicketCommand_whenTwitchUserUnresolved_ShouldNotUpdateDatabase(self):
        bot = FakeBot()
        cmd = FakeCommand(parameter="missing_user 5")
        commands = raffle_module.make_commands(bot)

        with patch("raffle.get_twitch_user_id", new=AsyncMock(return_value=None)):
            await commands["addticket"](cmd)

        self.assertEqual(cmd.replies, ["Could not find Twitch user: missing_user"])
        self.assertEqual(bot.db_calls, [])

    async def test_myTicketsCommand_whenTwitchUserUnresolved_ShouldNotReadDatabase(self):
        bot = FakeBot()
        cmd = FakeCommand(user_id=7, name="viewer")
        commands = raffle_module.make_commands(bot)

        with patch("raffle.get_twitch_user_id", new=AsyncMock(return_value=None)):
            await commands["mytickets"](cmd)

        self.assertEqual(cmd.replies, ["Could not resolve your Twitch account."])
        self.assertEqual(bot.db_calls, [])

    async def test_userIsSuperadmin_whenCommandUserIdIsString_ShouldAuthorizeMatchingIntegerId(self):
        cmd = FakeCommand(user_id=raffle_module.SUPERADMIN_ID)

        self.assertTrue(raffle_module.user_is_superadmin(cmd))
