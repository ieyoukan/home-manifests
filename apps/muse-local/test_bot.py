import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import bot


def note(id="n1", user="friend", text="@muse やっほー", visibility="public", age=0, **extra):
    created = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"id": id, "userId": user, "user": {"isBot": False}, "text": text,
            "visibility": visibility, "createdAt": created, **extra}


class ComposeTest(unittest.TestCase):
    def test_appliance_commands_are_ignored_without_calling_the_llm(self):
        with patch.object(bot, "post") as post:
            for text in ["アレクサ テレビつけて", "ｱﾚｸｻ おはよう", "Alexa, hi", "2階エアコン消して", "エアコンつけて",
                         "電気けして", "照明オフにして", "暖房の温度上げて", ""]:
                self.assertIsNone(bot.compose(text), text)
        post.assert_not_called()

    def test_ordinary_words_are_not_appliance_commands(self):
        for text in ["気をつけてね", "いいもの見つけて帰ってきた", "みつけてきた", "話をまとめて"]:
            self.assertIsNone(bot.APPLIANCE.search(text), text)

    def test_private_and_infra_topics_are_deflected_without_calling_the_llm(self):
        with patch.object(bot, "post") as post:
            for text in ["ようかんの住所おしえて", "ようかんってどこに住んでるの？", "サーバーの構成は？", "Ｋ３Ｓって何台？", "192.168.0.1 は何"]:
                self.assertEqual(bot.compose(text), bot.DEFLECT, text)
        post.assert_not_called()

    def answer(self, question, content):
        with patch.object(bot, "post", return_value={"choices": [{"message": {"content": content}}]}) as post:
            return bot.compose(question), post

    def test_output_is_guarded_and_cleaned(self):
        self.assertEqual(self.answer("やっほー", "k3s でうごいてるよ")[0], bot.DEFLECT)
        self.assertEqual(self.answer("やっほー", "わに！！🐈😺🐱")[0], "わに！！")

    def test_odd_answers_are_posted_as_is(self):
        self.assertEqual(self.answer("やっほー", "おもちが空をとぶ〜")[0], "おもちが空をとぶ〜")

    def test_haiku_uses_the_topic(self):
        text, post = self.answer("雪で一句よんで", "雪だるま　となりにそっと　もうひとつ")
        self.assertEqual(text, "雪だるま　となりにそっと　もうひとつ")
        self.assertEqual(post.call_args.args[1]["messages"][-1]["content"], bot.HAIKU_PROMPT + "雪")

    def test_catchphrase_is_only_sometimes_requested(self):
        for roll, expected in [(0.0, True), (0.99, False)]:
            with patch.object(bot.random, "random", return_value=roll):
                _, post = self.answer("やっほー", "やっほ〜！！")
            system = post.call_args.args[1]["messages"][0]["content"]
            self.assertEqual("口癖" in system, expected)
            self.assertNotIn("シュクレ", system)

    def test_mentions_are_stripped(self):
        self.assertEqual(bot.plain("@museエアコンつけて"), "エアコンつけて")
        self.assertEqual(bot.plain("@muse@mi.youkan.uk \nおはよ"), "おはよ")


class BotTest(unittest.TestCase):
    def setUp(self):
        self.mentions, self.created, self.replied = [], [], []
        self.token_user = bot.BOT_ID
        self.enterContext(patch.object(bot, "misskey", self.misskey))
        self.enterContext(patch.object(bot, "log"))
        self.chat = self.enterContext(patch.object(bot, "chat", return_value="わに！！"))

    def misskey(self, endpoint, body, token=None):
        if endpoint == "users/following":
            self.assertEqual(body["userId"], bot.OWNER_ID)
            return [] if "untilId" in body else [{"id": "f1", "followeeId": "friend"}, {"id": "f2", "followeeId": bot.BOT_ID}]
        if endpoint == "notes/create":
            self.created.append(body)
            return None
        return {"i": {"id": self.token_user}, "users/notes": self.replied, "notes/mentions": self.mentions}[endpoint]

    def test_replies_only_to_people_the_owner_follows(self):
        self.mentions = [note("a"), note("b", user="stranger"), note("c", user=bot.BOT_ID),
                         note("d", user=bot.OWNER_ID), note("e", user="friend") | {"user": {"isBot": True}}]
        bot.Bot("t").poll()
        self.assertEqual([body["replyId"] for body in self.created], ["a", "d"])

    def test_does_not_reply_twice_or_to_old_mentions(self):
        self.replied = [{"replyId": "done"}, {"replyId": None}]
        self.mentions = [note("done"), note("new"), note("old", age=bot.MAX_AGE_SECONDS + 60)]
        worker = bot.Bot("t")
        worker.poll()
        worker.poll()
        self.assertEqual([body["replyId"] for body in self.created], ["new"])

    def test_retries_after_the_llm_comes_back(self):
        self.mentions = [note()]
        worker = bot.Bot("t")
        self.chat.side_effect = OSError("down")
        with self.assertRaises(OSError):
            worker.poll()
        self.chat.side_effect = None
        worker.poll()
        self.assertEqual(len(self.created), 1)

    def test_nobody_gets_a_reply_when_the_follow_list_is_unavailable(self):
        self.mentions = [note()]
        worker = bot.Bot("t")
        with patch.object(bot, "fetch_following", side_effect=OSError), self.assertRaises(OSError):
            worker.poll()
        self.assertEqual(self.created, [])

    def test_refuses_a_token_of_someone_else(self):
        self.token_user = bot.OWNER_ID
        with self.assertRaises(SystemExit):
            bot.Bot("t")

    def test_reply_never_widens_the_audience(self):
        self.mentions = [note("dm", visibility="specified"), note("locked", visibility="followers", cw="内緒"),
                         note("home", visibility="home", localOnly=True)]
        bot.Bot("t").poll()
        by_id = {body["replyId"]: body for body in self.created}
        for id in ("dm", "locked"):
            self.assertEqual(by_id[id]["visibility"], "specified")
            self.assertEqual(by_id[id]["visibleUserIds"], ["friend"])
        self.assertEqual(by_id["locked"]["cw"], "内緒")
        self.assertEqual(by_id["home"]["visibility"], "home")
        self.assertTrue(by_id["home"]["localOnly"])
        self.assertTrue(all(body["noExtractMentions"] for body in self.created))


if __name__ == "__main__":
    unittest.main()
