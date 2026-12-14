"""Fetch the public profile once, with bounded retries and validated output."""

import argparse
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup


LOGGER = logging.getLogger(__name__)
PROFILE_URL = 'https://scholar.google.com/citations'
ATTEMPTS = 3


def parse_count(text):
    value = re.sub(r'[,\s\u00a0\u202f]', '', text)
    if not re.fullmatch(r'[0-9]+', value):
        raise ValueError(f'Invalid citation count: {text!r}')
    return int(value)


def parse_publications(soup, scholar_id):
    if soup.select_one('#gsc_a_b') is None:
        raise ValueError('Publication table is missing')
    publications = {}
    for row in soup.select('#gsc_a_b .gsc_a_tr'):
        title = row.select_one('a.gsc_a_at')
        count = row.select_one('a.gsc_a_ac')
        if title is None or count is None:
            raise ValueError('Incomplete publication row')
        publication_id = parse_qs(urlparse(title.get('href', '')).query).get(
            'citation_for_view', ['']
        )[0]
        if not publication_id.startswith(scholar_id + ':'):
            raise ValueError('Publication belongs to a different Scholar profile')
        bib = {'title': title.get_text(strip=True)}
        year = row.select_one('.gsc_a_y span')
        if year and year.get_text(strip=True):
            bib['pub_year'] = year.get_text(strip=True)
        publications[publication_id] = {
            'author_pub_id': publication_id,
            'bib': bib,
            # Scholar uses an empty cell for a paper with zero citations.
            'num_citations': parse_count(count.get_text(strip=True) or '0'),
        }
    return publications


def parse_profile(html, scholar_id):
    soup = BeautifulSoup(html, 'html.parser')
    name = soup.select_one('#gsc_prf_in')
    indices = soup.select('#gsc_rsb_st td.gsc_rsb_std')
    canonical = soup.select_one('link[rel="canonical"]')
    if name is None or not indices or canonical is None:
        raise ValueError('Scholar returned a block page or an incomplete profile')
    profile_id = parse_qs(urlparse(canonical.get('href', '')).query).get('user', [''])[0]
    if profile_id != scholar_id:
        raise ValueError('Scholar returned a different author profile')

    # Read the total before parsing papers: a broken paper row must not discard it.
    data = {
        'scholar_id': scholar_id,
        'name': name.get_text(strip=True),
        'citedby': parse_count(indices[0].get_text()),
        'source': 'GOOGLE_SCHOLAR_PROFILE',
    }
    for key, cell in zip(
        ['citedby5y', 'hindex', 'hindex5y', 'i10index', 'i10index5y'], indices[1:]
    ):
        data[key] = parse_count(cell.get_text())
    try:
        data['publications'] = parse_publications(soup, scholar_id)
        more = soup.select_one('#gsc_bpf_more')
        data['publications_complete'] = more is not None and more.has_attr('disabled')
    except ValueError as exc:
        LOGGER.warning('Keeping previous publication data: %s', exc)
    return data


def fetch_profile(scholar_id):
    for attempt in range(ATTEMPTS):
        try:
            response = requests.get(
                PROFILE_URL,
                params={'user': scholar_id, 'hl': 'en', 'pagesize': 100},
                headers={'User-Agent': 'Mozilla/5.0', 'Accept-Language': 'en-US,en;q=0.9'},
                timeout=(10, 20),
            )
            response.raise_for_status()
            return parse_profile(response.text, scholar_id)
        except (requests.RequestException, ValueError) as exc:
            LOGGER.warning('Scholar attempt %s/%s failed: %s', attempt + 1, ATTEMPTS, exc)
            if attempt == ATTEMPTS - 1:
                raise
            time.sleep(10 * (2 ** attempt))


def load_previous(path, scholar_id):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        LOGGER.warning('Ignoring unreadable cached data: %s', exc)
        return {}
    if not isinstance(data, dict) or data.get('scholar_id') != scholar_id:
        LOGGER.warning('Ignoring invalid cached data or a different Scholar profile')
        return {}
    if not isinstance(data.get('publications', {}), dict):
        LOGGER.warning('Ignoring invalid cached publication data')
        return {}
    return data


def save_results(profile, previous, results):
    # Prune removed/merged papers only when Scholar confirms the full list.
    previous_publications = previous.get('publications', {})
    publications = {} if profile.get('publications_complete') else dict(previous_publications)
    for publication_id, publication in profile.get('publications', {}).items():
        old = previous_publications.get(publication_id, {})
        publications[publication_id] = {
            **old, **publication, 'bib': {**old.get('bib', {}), **publication['bib']}
        }
    updated = datetime.now(timezone.utc).isoformat()
    data = {**previous, **profile, 'publications': publications, 'updated': updated}
    if 'publications' in profile:
        data['publications_updated'] = updated
    shield = {'schemaVersion': 1, 'label': 'citations', 'message': str(data['citedby'])}
    results.mkdir(parents=True, exist_ok=True)
    for filename, payload in [('gs_data.json', data), ('gs_data_shieldsio.json', shield)]:
        target = results / filename
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        temporary.replace(target)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previous', type=Path, default=Path('results/gs_data.json'))
    parser.add_argument('--results', type=Path, default=Path('results'))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    scholar_id = os.environ.get('GOOGLE_SCHOLAR_ID', '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', scholar_id):
        raise ValueError('GOOGLE_SCHOLAR_ID must contain a valid Scholar author ID')
    previous = load_previous(args.previous, scholar_id)
    try:
        profile = fetch_profile(scholar_id)
    except (requests.RequestException, ValueError):
        # Fail visibly, leave the published snapshot and its timestamp untouched.
        LOGGER.error('No fresh Scholar data; the last published citations remain available')
        raise
    data = save_results(profile, previous, args.results)
    LOGGER.info('Updated total citations: %s; saved papers: %s', data['citedby'], len(data['publications']))
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as output:
            output.write(f"Google Scholar: **{data['citedby']} citations**. Updated: {data['updated']}.\n")


if __name__ == '__main__':
    main()
