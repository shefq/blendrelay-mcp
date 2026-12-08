import json
import tempfile
import time
import unittest
from pathlib import Path

from blendrelay_blender import chat_store, conversation


def turn(text, done=True, **footer):
    items = [dict(kind='user', text=text, images=[]), dict(kind='tool', text='edit', ok=True),
             dict(kind='text', text='Done.', _cache={'rows': object()})]
    if done:
        items.append(dict(kind='footer', text='Finished in 3s', state='end', **footer))
    return items


class ChatStoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='blendrelay-chats-')) / 'chats'

    def test_a_saved_chat_comes_back_without_drawing_caches(self):
        chat = chat_store.new_id()
        chat_store.save(self.folder, chat, turn('make a tree', checkpoint='abc'), sessions={'CLAUDE': 'session-1'})
        loaded = chat_store.current(self.folder)
        self.assertEqual(loaded['id'], chat)
        self.assertEqual([item['kind'] for item in loaded['items']], ['user', 'tool', 'text', 'footer'])
        self.assertNotIn('_cache', loaded['items'][2])
        self.assertEqual(loaded['items'][3]['checkpoint'], 'abc')
        self.assertEqual(loaded['sessions'], {'CLAUDE': 'session-1'})
        self.assertFalse(loaded['interrupted'])

    def test_an_unfinished_turn_is_reported_with_its_checkpoint(self):
        chat = chat_store.new_id()
        chat_store.save(self.folder, chat, turn('first') + turn('second', done=False), checkpoint='before-second')
        loaded = chat_store.load(self.folder, chat)
        self.assertTrue(loaded['interrupted'])
        self.assertEqual(loaded['checkpoint'], 'before-second')

    def test_listing_is_newest_first_and_titled_by_the_first_message(self):
        first, second = chat_store.new_id(), chat_store.new_id()
        chat_store.save(self.folder, first, turn('an old chat'), now=1000.0)
        chat_store.save(self.folder, second, turn('x' * 90) + turn('more'), now=2000.0)
        listing = chat_store.listing(self.folder)
        self.assertEqual([entry['id'] for entry in listing], [second, first])
        self.assertEqual(listing[1]['title'], 'an old chat')
        self.assertEqual(len(listing[0]['title']), chat_store.TITLE_LENGTH)
        self.assertEqual(listing[0]['turns'], 2)

    def test_a_new_chat_is_remembered_as_empty(self):
        chat = chat_store.new_id()
        chat_store.save(self.folder, chat, turn('hello'))
        chat_store.set_current(self.folder, '')
        self.assertIsNone(chat_store.current(self.folder))
        self.assertEqual(len(chat_store.listing(self.folder)), 1)   # Still in the history.
        self.assertIsNone(chat_store.save(self.folder, chat_store.new_id(), []))

    def test_only_the_newest_chats_are_kept(self):
        ids = [chat_store.new_id() for _ in range(chat_store.KEEP + 3)]
        for position, chat in enumerate(ids):
            chat_store.save(self.folder, chat, turn(f'chat {position}'), now=1000.0 + position)
        self.assertEqual(len(chat_store.listing(self.folder)), chat_store.KEEP)
        self.assertFalse((self.folder / (ids[0] + '.json')).exists())
        self.assertTrue((self.folder / (ids[-1] + '.json')).exists())

    def test_bad_ids_and_damaged_files_are_refused(self):
        self.assertIsNone(chat_store.load(self.folder, '../../secrets'))
        with self.assertRaises(ValueError):
            chat_store.save(self.folder, 'not-an-id', turn('x'))
        chat = chat_store.new_id()
        chat_store.save(self.folder, chat, turn('x'))
        (self.folder / (chat + '.json')).write_text('{broken', encoding='utf-8')
        self.assertIsNone(chat_store.load(self.folder, chat))
        (self.folder / 'index.json').write_text('[]', encoding='utf-8')
        self.assertEqual(chat_store.listing(self.folder), [])

    def test_delete_removes_the_chat_and_forgets_it_as_current(self):
        chat = chat_store.new_id()
        chat_store.save(self.folder, chat, turn('x'))
        self.assertTrue(chat_store.delete(self.folder, chat))
        self.assertEqual(chat_store.listing(self.folder), [])
        self.assertIsNone(chat_store.current(self.folder))

    def test_a_chat_counts_its_checkpoints_and_its_own_pictures(self):
        workspace = self.folder.parent
        versions = workspace / 'scene_versions'
        versions.mkdir(parents=True)
        before, after, open_turn = chat_store.new_id(), chat_store.new_id(), chat_store.new_id()
        (versions / (before + '.blend')).write_bytes(b'b' * 1000)
        (versions / (after + '.blend')).write_bytes(b'a' * 2000)
        (versions / (open_turn + '.blend')).write_bytes(b'o' * 400)
        (versions / (chat_store.new_id() + '.blend')).write_bytes(b'x' * 9000)   # Another chat's.
        capture = workspace / 'screenshots' / 'view.png'
        capture.parent.mkdir()
        capture.write_bytes(b'p' * 300)
        elsewhere = Path(tempfile.mkdtemp(prefix='blendrelay-own-')) / 'reference.png'
        elsewhere.write_bytes(b'r' * 50000)                                       # The user's own file.
        items = [dict(kind='user', text='go', images=[str(elsewhere)]),
                 dict(kind='images', paths=[str(capture), str(workspace / 'gone.png')]),
                 dict(kind='footer', text='Finished', state='end', checkpoint=before, saved=after),
                 dict(kind='user', text='again', images=[])]
        chat = chat_store.new_id()
        chat_store.save(self.folder, chat, items, checkpoint=open_turn)
        used = chat_store.files(self.folder, chat, data_root=workspace)
        chat_file = (self.folder / (chat + '.json')).stat().st_size
        self.assertEqual(sum(used.values()), chat_file + 1000 + 2000 + 400 + 300)
        self.assertNotIn(str(elsewhere), used)
        self.assertEqual(chat_store.files(self.folder, 'nope'), {})

    def test_sizes_read_naturally(self):
        self.assertEqual(chat_store.size_text(0), '0 KB')
        self.assertEqual(chat_store.size_text(200), '1 KB')
        self.assertEqual(chat_store.size_text(640 * 1024), '640 KB')
        self.assertEqual(chat_store.size_text(int(14.2 * 1024 ** 2)), '14.2 MB')
        self.assertEqual(chat_store.size_text(int(1.25 * 1024 ** 3)), '1.25 GB')

    def test_dates_read_naturally(self):
        now = time.mktime((2026, 12, 4, 15, 0, 0, 0, 0, -1))
        self.assertEqual(chat_store.when(now - 3600, now), '14:00')
        self.assertEqual(chat_store.when(now - 86400, now), 'Yesterday')
        self.assertEqual(chat_store.when(now - 10 * 86400, now), '24 Nov')

    def test_agent_conversations_can_be_replaced_as_a_whole(self):
        path = self.folder.parent / 'conversations' / 'state.json'
        conversation.save(path, 'CODEX', 'old-thread')
        conversation.replace(path, {'CLAUDE': 'session-9', 'CODEX': None})
        self.assertEqual(json.loads(path.read_text(encoding='utf8')), {'CLAUDE': 'session-9'})
        conversation.replace(path, {})
        self.assertEqual(conversation.load(path), {})


if __name__ == '__main__':
    unittest.main()
