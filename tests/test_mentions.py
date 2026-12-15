import unittest

from atelier_agent import cog


class FakeMember:
    def __init__(self, user_id: int, bot: bool = False):
        self.id = user_id
        self.bot = bot


class FakeGuild:
    def __init__(self, members):
        self.members = {member.id: member for member in members}

    def get_member(self, user_id: int):
        return self.members.get(user_id)


class MentionTests(unittest.TestCase):
    def setUp(self):
        self._store = cog.store
        cog.store = None

    def tearDown(self):
        cog.store = self._store

    def test_extract_multiple_mentions_dedupes_and_ignores_roles(self):
        text = "hey <@300> and <@!400>, <@300> again <@&500> @everyone"
        self.assertEqual(cog._extract_user_mention_ids(text), [300, 400])

    def test_extract_mentions_caps_limit(self):
        text = " ".join(f"<@{i}>" for i in range(600, 612))
        self.assertEqual(len(cog._extract_user_mention_ids(text)), cog.MAX_USER_MENTIONS)

    def test_reply_allows_human_members_only(self):
        guild = FakeGuild([FakeMember(300), FakeMember(400), FakeMember(999, bot=True)])
        mentions = cog._reply_allowed_mentions("hi <@300> <@400> <@999> <@&500> @everyone", guild, bot_id=999)
        self.assertEqual(sorted(user.id for user in mentions.users), [300, 400])
        self.assertIs(mentions.roles, False)
        self.assertIs(mentions.everyone, False)
        self.assertIs(mentions.replied_user, True)

    def test_reply_without_valid_mentions_uses_no_mentions(self):
        guild = FakeGuild([FakeMember(300, bot=True)])
        mentions = cog._reply_allowed_mentions("hi <@300> <@777>", guild, bot_id=999)
        self.assertIs(mentions, cog.NO_MENTIONS)
        self.assertIs(mentions.users, False)


if __name__ == "__main__":
    unittest.main()
