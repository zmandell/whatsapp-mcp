import os
import sqlite3
import unittest

import whatsapp
from test_names import build_dbs

CHAT = "15550001111@s.whatsapp.net"


def make_folder(with_reply_column=True):
    folder = build_dbs(
        contacts=[(CHAT, "Maria", "Maria Lopez", "", "")],
        lid_map=[],
        chats=[(CHAT, "Maria Lopez", "2026-12-11 10:00:00")],
    )
    db = sqlite3.connect(os.path.join(folder, "messages.db"))
    if with_reply_column:
        db.execute("ALTER TABLE messages ADD COLUMN reply_to_id TEXT")
    rows = [
        ("PDF1", "15550001111", "here's the invoice", "2026-12-11 09:00:00", 0, "document", "invoice.pdf"),
        ("IMG1", "15550001111", "", "2026-12-11 09:01:00", 0, "image", "image_20261211_090100.jpg"),
        ("TXT1", "15550001111", "can you pay by friday?", "2026-12-11 09:02:00", 0, None, None),
    ]
    db.executemany(
        "INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(i, CHAT, s, c, t, me, mt, fn) for i, s, c, t, me, mt, fn in rows],
    )
    if with_reply_column:
        db.executemany(
            "INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, reply_to_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("R1", CHAT, "me", "looks good, paying today", "2026-12-11 09:05:00", 1, "PDF1"),
                ("R2", CHAT, "me", "nice photo", "2026-12-11 09:06:00", 1, "IMG1"),
                ("R3", CHAT, "me", "yes", "2026-12-11 09:07:00", 1, "TXT1"),
                ("R4", CHAT, "me", "re: old thing", "2026-12-11 09:08:00", 1, "GONE"),
            ],
        )
    db.commit()
    db.close()
    return folder


class ReplyLinkTests(unittest.TestCase):
    def use(self, folder):
        whatsapp.MESSAGES_DB_PATH = os.path.join(folder, "messages.db")
        whatsapp.WHATSAPP_DB_PATH = os.path.join(folder, "whatsapp.db")
        whatsapp._name_cache.clear()

    def lines(self, **kwargs):
        out = whatsapp.list_messages(chat_jid=CHAT, include_context=False, limit=50, **kwargs)
        return {line.split("From: ", 1)[1].split(": ", 1)[1]: line for line in out.strip().splitlines()
                if "From: " in line}

    def test_media_message_shows_file_name_and_id(self):
        self.use(make_folder())
        out = whatsapp.list_messages(chat_jid=CHAT, include_context=False)
        self.assertIn(f"[document invoice.pdf - Message ID: PDF1 - Chat JID: {CHAT}] here's the invoice", out)
        self.assertIn("[image image_20261211_090100.jpg - Message ID: IMG1", out)

    def test_reply_points_at_the_quoted_file(self):
        self.use(make_folder())
        out = whatsapp.list_messages(chat_jid=CHAT, include_context=False)
        self.assertIn("[reply to Message ID: PDF1 (document invoice.pdf)] looks good, paying today", out)
        self.assertIn("[reply to Message ID: IMG1 (image image_20261211_090100.jpg)] nice photo", out)

    def test_reply_to_text_quotes_the_text(self):
        self.use(make_folder())
        out = whatsapp.list_messages(chat_jid=CHAT, include_context=False)
        self.assertIn('[reply to Message ID: TXT1 ("can you pay by friday?")] yes', out)

    def test_reply_to_message_not_in_history(self):
        self.use(make_folder())
        out = whatsapp.list_messages(chat_jid=CHAT, include_context=False)
        self.assertIn("[reply to Message ID: GONE (not in local history)] re: old thing", out)

    def test_context_view_carries_reply_links(self):
        self.use(make_folder())
        ctx = whatsapp.get_message_context("R1", before=2, after=1)
        self.assertEqual(ctx.message.reply_to_id, "PDF1")
        self.assertEqual([m.id for m in ctx.before], ["TXT1", "IMG1"])
        self.assertEqual(ctx.before[1].filename, "image_20261211_090100.jpg")

    def test_database_from_older_bridge_still_lists(self):
        self.use(make_folder(with_reply_column=False))
        out = whatsapp.list_messages(chat_jid=CHAT, include_context=True)
        self.assertIn("[document invoice.pdf - Message ID: PDF1", out)
        self.assertNotIn("reply to", out)


if __name__ == "__main__":
    unittest.main()
