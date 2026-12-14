import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import requests

import main as crawler


SCHOLAR_ID = 'DqU2TTEAAAAJ'
PUBLICATION_ID = SCHOLAR_ID + ':paper'


def profile_html(total='1,234', paper_count='12'):
    return f'''
        <link rel="canonical" href="https://scholar.google.com/citations?user={SCHOLAR_ID}">
        <div id="gsc_prf_in">Yitian Shi</div>
        <table id="gsc_rsb_st"><tr>
          <td class="gsc_rsb_std">{total}</td><td class="gsc_rsb_std">123</td>
          <td class="gsc_rsb_std">8</td><td class="gsc_rsb_std">7</td>
          <td class="gsc_rsb_std">6</td><td class="gsc_rsb_std">5</td>
        </tr></table>
        <table><tbody id="gsc_a_b"><tr class="gsc_a_tr">
          <td><a class="gsc_a_at" href="/citations?citation_for_view={PUBLICATION_ID}">A paper</a></td>
          <td><a class="gsc_a_ac">{paper_count}</a></td>
          <td class="gsc_a_y"><span>2026</span></td>
        </tr></tbody></table>
    '''


class ProfileTests(unittest.TestCase):
    def test_reads_author_total_and_papers_from_one_page(self):
        data = crawler.parse_profile(profile_html(), SCHOLAR_ID)
        self.assertEqual(data['scholar_id'], SCHOLAR_ID)
        self.assertEqual(data['citedby'], 1234)
        self.assertEqual(data['hindex'], 8)
        self.assertEqual(data['i10index'], 6)
        self.assertEqual(data['publications'][PUBLICATION_ID]['num_citations'], 12)
        self.assertEqual(data['publications'][PUBLICATION_ID]['bib'], {
            'title': 'A paper', 'pub_year': '2026'
        })

    def test_zero_total_and_uncited_paper(self):
        data = crawler.parse_profile(profile_html(total='0', paper_count=''), SCHOLAR_ID)
        self.assertEqual(data['citedby'], 0)
        self.assertEqual(data['publications'][PUBLICATION_ID]['num_citations'], 0)

    def test_rejects_block_page_and_invalid_total(self):
        for html in ['<html>Please solve this CAPTCHA</html>', profile_html(total='?'),
                     profile_html(total='-1'), profile_html(total='')]:
            with self.subTest(html=html), self.assertRaises(ValueError):
                crawler.parse_profile(html, SCHOLAR_ID)

    def test_rejects_redirect_to_different_author(self):
        html = profile_html().replace('user=' + SCHOLAR_ID, 'user=another-author')
        with self.assertRaises(ValueError):
            crawler.parse_profile(html, SCHOLAR_ID)

    def test_broken_paper_does_not_discard_total(self):
        with self.assertLogs(crawler.LOGGER, level='WARNING'):
            data = crawler.parse_profile(profile_html(paper_count='?'), SCHOLAR_ID)
        self.assertEqual(data['citedby'], 1234)
        self.assertNotIn('publications', data)

    def test_missing_papers_table_does_not_claim_a_paper_refresh(self):
        html = profile_html().replace('id="gsc_a_b"', 'id="missing-table"')
        with self.assertLogs(crawler.LOGGER, level='WARNING'):
            data = crawler.parse_profile(html, SCHOLAR_ID)
        self.assertEqual(data['citedby'], 1234)
        self.assertNotIn('publications', data)

    def test_identifies_a_complete_publication_list(self):
        html = profile_html() + '<button id="gsc_bpf_more" disabled>Show more</button>'
        self.assertTrue(crawler.parse_profile(html, SCHOLAR_ID)['publications_complete'])
        self.assertFalse(crawler.parse_profile(profile_html(), SCHOLAR_ID)['publications_complete'])


class FetchTests(unittest.TestCase):
    @patch.object(crawler.time, 'sleep')
    @patch.object(crawler.requests, 'get')
    def test_recovers_after_timeout_and_http_429(self, get, sleep):
        limited = Mock()
        limited.raise_for_status.side_effect = requests.HTTPError('429 Too Many Requests')
        success = Mock(text=profile_html())
        get.side_effect = [requests.Timeout('timeout'), limited, success]
        with self.assertLogs(crawler.LOGGER, level='WARNING'):
            data = crawler.fetch_profile(SCHOLAR_ID)
        self.assertEqual(data['citedby'], 1234)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(10), call(20)])
        self.assertTrue(all(c.kwargs['timeout'] == (10, 20) for c in get.call_args_list))

    @patch.object(crawler.time, 'sleep')
    @patch.object(crawler.requests, 'get')
    def test_block_pages_stop_after_three_attempts(self, get, sleep):
        get.return_value = Mock(text='<html>CAPTCHA</html>')
        with self.assertLogs(crawler.LOGGER, level='WARNING'), self.assertRaises(ValueError):
            crawler.fetch_profile(SCHOLAR_ID)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_count, 2)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.results = Path(self.directory.name)
        self.previous = {
            'scholar_id': SCHOLAR_ID, 'citedby': 1500, 'updated': '2026-12-05T08:00:00+00:00',
            'publications_updated': '2026-12-05T08:00:00+00:00',
            'publications': {
                PUBLICATION_ID: {'num_citations': 9, 'bib': {'title': 'A paper', 'author': 'Y Shi'}},
                SCHOLAR_ID + ':older': {'num_citations': 2, 'bib': {'title': 'Older paper'}},
            },
        }

    def test_updates_total_and_shield_and_retains_unreturned_papers(self):
        profile = crawler.parse_profile(profile_html(), SCHOLAR_ID)
        data = crawler.save_results(profile, self.previous, self.results)
        self.assertEqual(data['citedby'], 1234)  # Scholar can legitimately lower its count.
        self.assertNotEqual(data['updated'], self.previous['updated'])
        self.assertEqual(len(data['publications']), 2)
        self.assertEqual(data['publications'][PUBLICATION_ID]['num_citations'], 12)
        self.assertEqual(data['publications'][PUBLICATION_ID]['bib']['author'], 'Y Shi')
        self.assertEqual(json.loads((self.results / 'gs_data.json').read_text()), data)
        shield = json.loads((self.results / 'gs_data_shieldsio.json').read_text())
        self.assertEqual(shield['message'], '1234')
        self.assertEqual(list(self.results.glob('*.tmp')), [])
        self.assertEqual(self.previous['citedby'], 1500)

    def test_total_only_refresh_keeps_papers_and_their_timestamp(self):
        data = crawler.save_results({'scholar_id': SCHOLAR_ID, 'citedby': 1600},
                                    self.previous, self.results)
        self.assertEqual(data['publications'], self.previous['publications'])
        self.assertEqual(data['publications_updated'], self.previous['publications_updated'])
        self.assertNotEqual(data['updated'], self.previous['updated'])

    def test_complete_list_removes_obsolete_papers_and_keeps_metadata(self):
        html = profile_html() + '<button id="gsc_bpf_more" disabled>Show more</button>'
        profile = crawler.parse_profile(html, SCHOLAR_ID)
        data = crawler.save_results(profile, self.previous, self.results)
        self.assertEqual(set(data['publications']), {PUBLICATION_ID})
        self.assertEqual(data['publications'][PUBLICATION_ID]['bib']['author'], 'Y Shi')

    def test_network_failure_leaves_files_and_timestamp_untouched(self):
        snapshot = json.dumps(self.previous)
        target = self.results / 'gs_data.json'
        target.write_text(snapshot)
        shield = self.results / 'gs_data_shieldsio.json'
        shield.write_text('{"message":"1500"}')
        argv = ['main.py', '--results', str(self.results), '--previous', str(target)]
        with patch.dict(os.environ, {'GOOGLE_SCHOLAR_ID': SCHOLAR_ID}), \
             patch('sys.argv', argv), \
             patch.object(crawler, 'fetch_profile', side_effect=requests.Timeout()), \
             self.assertLogs(crawler.LOGGER, level='ERROR'), \
             self.assertRaises(requests.Timeout):
            crawler.main()
        self.assertEqual(target.read_text(), snapshot)
        self.assertEqual(shield.read_text(), '{"message":"1500"}')

    def test_missing_and_foreign_cache(self):
        path = self.results / 'previous.json'
        self.assertEqual(crawler.load_previous(path, SCHOLAR_ID), {})
        path.write_text(json.dumps({'scholar_id': 'another-author', 'citedby': 999999}))
        with self.assertLogs(crawler.LOGGER, level='WARNING'):
            self.assertEqual(crawler.load_previous(path, SCHOLAR_ID), {})

    def test_bad_cache_does_not_prevent_a_fresh_fetch(self):
        path = self.results / 'previous.json'
        for content in ['{', 'null', '[]', json.dumps({'scholar_id': SCHOLAR_ID, 'publications': []})]:
            path.write_text(content)
            with self.subTest(content=content), self.assertLogs(crawler.LOGGER, level='WARNING'):
                self.assertEqual(crawler.load_previous(path, SCHOLAR_ID), {})


if __name__ == '__main__':
    unittest.main()
