// Run with: node google_scholar_crawler/test_frontend.js
const assert = require('assert')
const fs = require('fs')
const path = require('path')
const vm = require('vm')

const template = fs.readFileSync(path.join(__dirname, '../_includes/fetch_google_scholar_stats.html'), 'utf8')
const repository = 'YitianShi/yitianshi.github.io'
const rawUrl = 'https://raw.githubusercontent.com/' + repository + '/google-scholar-stats/gs_data.json'
const cdnUrl = 'https://cdn.jsdelivr.net/gh/' + repository + '@google-scholar-stats/gs_data.json'
const publicationId = 'DqU2TTEAAAAJ:paper'
const snapshot = (total, updated) => ({
    citedby: total, updated: updated || '2026-12-14T12:00:00Z',
    publications: {
        [publicationId]: {bib: {title: 'A paper: uncertainty-aware grasping'}, num_citations: 12}
    }
})

function run(options) {
    const total = {textContent: '242', parentNode: {}}
    const byId = {textContent: '', getAttribute: name => name === 'data' ? publicationId : null}
    const byTitle = {textContent: '', getAttribute: name => ({
        'data-title': 'A paper: Uncertainty–aware grasping', 'data-label': '引用'
    })[name] || null}
    const requests = []
    let cache = options.cache || null
    const source = template
        .replace(/<\/?script>/g, '')
        .replace('{{ site.repository | jsonify }}', JSON.stringify(repository))
        .replace(/{% if site.google_scholar_stats_use_cdn %}([\s\S]*?){% else %}([\s\S]*?){% endif %}/,
            (_, yes, no) => options.cdn ? yes : no)
    const $ = () => ({ready: callback => callback()})
    $.ajax = request => {
        const outcome = options.responses[requests.length]
        assert(outcome, 'Unexpected extra request')
        assert.strictEqual(request.timeout, 8000)
        requests.push(request.url)
        const result = {
            done(callback) { if (!outcome.error) callback(outcome.data); return result },
            fail(callback) { if (outcome.error) callback(); return result }
        }
        return result
    }
    vm.runInNewContext(source, {
        $, document: {
            getElementById: () => total,
            getElementsByClassName: () => [byId, byTitle]
        },
        console: {warn() {}},
        localStorage: {
            getItem() { if (options.noStorage) throw Error('Storage disabled'); return cache },
            setItem(key, value) { if (options.noStorage) throw Error('Storage disabled'); cache = value }
        }
    })
    return {total, byId, byTitle, requests, cache}
}

let result = run({responses: [{data: snapshot(250)}]})
assert.deepStrictEqual(result.requests, [rawUrl])
assert.strictEqual(result.total.textContent, 250)
assert.strictEqual(result.byId.textContent, '| Citations: 12')
assert.strictEqual(result.byTitle.textContent, '| 引用: 12')
assert(result.total.parentNode.title.includes('2026-12-14'))

result = run({responses: [{error: true}, {data: snapshot(250)}]})
assert.deepStrictEqual(result.requests, [rawUrl, cdnUrl])
assert.strictEqual(result.total.textContent, 250)

result = run({cdn: true, responses: [{error: true}, {data: snapshot(250)}]})
assert.deepStrictEqual(result.requests, [cdnUrl, rawUrl])

for (const citedby of [null, -1, '12garbage', {}, []]) {
    result = run({responses: [{data: {citedby}}, {data: snapshot(250)}]})
    assert.deepStrictEqual(result.requests, [rawUrl, cdnUrl])
    assert.strictEqual(result.total.textContent, 250)
}

result = run({responses: [{data: {citedby: 250, updated: 12345}}, {data: snapshot(250)}]})
assert.deepStrictEqual(result.requests, [rawUrl, cdnUrl])

result = run({cache: '{broken', responses: [{data: snapshot(250)}]})
assert.strictEqual(result.total.textContent, 250)

result = run({noStorage: true, responses: [{data: snapshot(250)}]})
assert.strictEqual(result.total.textContent, 250)

result = run({cache: JSON.stringify(snapshot(255)), responses: [{error: true}, {error: true}]})
assert.strictEqual(result.total.textContent, 255)
assert.strictEqual(result.byId.textContent, '| Citations: 12')

result = run({cache: JSON.stringify(snapshot(255)), responses: [
    {error: true}, {data: snapshot(232, '2026-12-05T12:00:00Z')}
]})
assert.strictEqual(result.total.textContent, 255)
assert.strictEqual(JSON.parse(result.cache).citedby, 255)

result = run({cache: JSON.stringify(snapshot(255, '2026-12-05T12:00:00Z')),
    responses: [{data: snapshot(240)}]})
assert.strictEqual(result.total.textContent, 240)

result = run({responses: [{error: true}, {error: true}]})
assert.strictEqual(result.total.textContent, '242')
console.log('Frontend checks passed: fallback, cached data, validation, timestamps, bilingual paper matching.')
