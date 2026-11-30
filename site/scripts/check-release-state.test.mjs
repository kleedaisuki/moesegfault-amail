/** Regression tests for route-local release-state acceptance. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { checkReleaseState, checkPublishedRelease } from './check-release-state.mjs';
import { candidateServiceNotice as serviceNotice, lastRustReleaseUrl, downloadsForVersion, releaseDownloads, releaseVersion, releaseTagUrl as tagUrl } from '../src/releaseDownloads.mjs';

const releasesUrl = 'https://github.com/kleedaisuki/moesegfault-amail/releases';
const headers = readFileSync(new URL('../public/_headers', import.meta.url), 'utf8');
const macosLink = '<a href="/manual/#macos-download-compatibility">macOS 版本要求</a>';
const macosNotice = `<aside id="macos-download-compatibility">sw_vers -productVersion、macOS 12 或更新版本。SHA256SUMS。
  <a href="${lastRustReleaseUrl}">最后的 Rust 版 v0.4.0</a></aside>`;
const claims = {
  index: [`${releaseVersion} 尚未发布`, `${releaseVersion} 已发布`],
  'manual/index': [`${releaseVersion} 尚未开放下载`, `${releaseVersion} 已发布`],
  'changelog/index': [`${releaseVersion} 仍在验收`, `${releaseVersion} 已正式发布`],
};

test('live release requires actual publication and all twelve exact public assets', () => {
  const release = { tag_name: releaseVersion, draft: false, prerelease: false,
    published_at: '2026-10-03T00:00:00Z', html_url: tagUrl,
    assets: releaseDownloads.map((asset) => ({ name: asset.name, browser_download_url: asset.href, size: 1 })) };
  assert.doesNotThrow(() => checkPublishedRelease(release));
  for (const change of [{ draft: true }, { prerelease: true }, { published_at: null },
    { tag_name: 'v0.1.0' }, { assets: release.assets.slice(1) },
    { assets: [...release.assets, { name: 'unexpected.zip', browser_download_url: 'https://example.org', size: 1 }] },
    { assets: [release.assets[0], ...release.assets.slice(0, -1)] }]) {
    assert.throws(() => checkPublishedRelease({ ...release, ...change }));
  }
});

/** Build minimal rendered-page fixtures, including each page's release link. */
function fixture(state) {
  return Object.fromEntries(Object.entries(claims).map(([path, [candidate, published]]) => [
    path,
    `<a href="/manual/">Manual</a><a href="/changelog/">Changelog</a>
     ${path === 'manual/index' ? '<nav aria-label="用户手册目录"></nav>' : ''}
     ${path === 'changelog/index' ? '<nav aria-label="更新日志目录"></nav>' : ''}
     ${path === 'changelog/index' ? `<h2 id="${releaseVersion}">${releaseVersion}</h2><a href="#${releaseVersion}">${releaseVersion}</a><h2 id="v0.4.0">v0.4.0</h2><a href="#v0.4.0">v0.4.0</a><h2 id="v0.3.3">v0.3.3</h2><a href="#v0.3.3">v0.3.3</a><h2 id="v0.3.2">v0.3.2</h2><a href="#v0.3.2">v0.3.2</a><h2 id="v0.3.1">v0.3.1</h2><a href="#v0.3.1">v0.3.1</a><h2 id="v0.3.0">v0.3.0</h2><a href="#v0.3.0">v0.3.0</a><h2 id="v0.2.0">v0.2.0</h2><a href="#v0.2.0">v0.2.0</a><h2 id="v0.1.0">v0.1.0</h2><a href="#v0.1.0">v0.1.0</a>` : ''}
     <p>${state === 'candidate' ? candidate : published}</p>
     ${state === 'candidate' ? `<p>${serviceNotice}</p>` : ''}
     ${state === 'published' && path === 'index' ? macosLink : ''}
     ${state === 'published' && path === 'manual/index' ? macosNotice : ''}
     ${state === 'published' && path === 'manual/index' ? releaseDownloads.map((asset) => `<a href="${asset.href}">${asset.label}</a>`).join('') : ''}
     ${state === 'published' || path !== 'index' ? `<a href="${state === 'published' ? tagUrl : releasesUrl}">Release</a>` : ''}`,
  ]));
}

for (const state of ['candidate', 'published']) {
  test(`${state} pages pass independently`, () => {
    assert.doesNotThrow(() => checkReleaseState(state, fixture(state), headers));
  });

  for (const path of Object.keys(claims)) {
    test(`${state} ${path}: missing status fails even when other pages have it`, () => {
      const pages = fixture(state);
      pages[path] = pages[path].replace(claims[path][state === 'candidate' ? 0 : 1], 'status removed');
      assert.throws(() => checkReleaseState(state, pages, headers), /incorrect .* release copy/);
    });

    test(`${state} ${path}: wrong link fails`, () => {
      const pages = fixture(state);
      if (state === 'published') {
        pages[path] = pages[path].replace(`href="${tagUrl}">Release`, `href="${tagUrl}-wrong">Release`);
        assert.throws(() => checkReleaseState(state, pages, headers), /exact .* Release link/);
      } else if (path === 'index') {
        pages[path] += `<a href="${tagUrl}">premature</a>`;
        assert.throws(() => checkReleaseState(state, pages, headers), /unpublished .* Release link/);
      } else {
        pages[path] = pages[path].replace(`href="${releasesUrl}"`, `href="${releasesUrl}/wrong"`);
        assert.throws(() => checkReleaseState(state, pages, headers), /generic candidate Releases link/);
      }
    });

    if (state === 'published' || path !== 'index') {
      test(`${state} ${path}: data-href cannot substitute for href`, () => {
        const pages = fixture(state);
        const url = state === 'published' ? tagUrl : releasesUrl;
        pages[path] = pages[path].replace(`href="${url}">Release`, `data-href="${url}">Release`);
        assert.throws(() => checkReleaseState(state, pages, headers), /[Rr]elease[s]? link is missing/);
      });
    }
  }
}

test('current and historical changelog records and TOCs are required in both states', () => {
  for (const state of ['candidate', 'published']) {
    for (const version of [releaseVersion, 'v0.4.0', 'v0.3.3', 'v0.3.2', 'v0.3.1', 'v0.3.0', 'v0.2.0', 'v0.1.0']) {
      for (const marker of [`id="${version}"`, `href="#${version}"`]) {
        const pages = fixture(state);
        pages['changelog/index'] = pages['changelog/index'].replace(marker, 'removed');
        assert.throws(() => checkReleaseState(state, pages, headers), /changelog entry/);
      }
    }
  }
});

test('published current changelog cannot retain staging claims', () => {
  const pages = fixture('published');
  pages['changelog/index'] += '<p>staging 候选</p>';
  assert.throws(() => checkReleaseState('published', pages, headers), /candidate claims/);
});

test('published HTML noindex fails on any page', () => {
  for (const path of Object.keys(claims)) {
    const pages = fixture('published');
    pages[path] += '<meta name="robots" content="noindex">';
    assert.throws(() => checkReleaseState('published', pages, headers), /HTML noindex/);
  }
});

test('staging-only noindex header rule cannot expand to production', () => {
  assert.throws(() => checkReleaseState('published', fixture('published'), headers.replace('amail-staging', 'amail')), /staging-only noindex/);
});

test('candidate service disclaimer is required locally and cannot leak into published output', () => {
  for (const path of Object.keys(claims)) {
    const candidate = fixture('candidate');
    candidate[path] = candidate[path].replace(serviceNotice, 'removed');
    assert.throws(() => checkReleaseState('candidate', candidate, headers), /service-availability boundary/);
    const published = fixture('published');
    published[path] += `<p>${serviceNotice}</p>`;
    assert.throws(() => checkReleaseState('published', published, headers), /service-availability boundary/);
  }
});

test('published manual exposes every CLI, Skill and checksum download', () => {
  assert.equal(releaseDownloads.length, 12);
  for (const asset of releaseDownloads) {
    const pages = fixture('published');
    pages['manual/index'] = pages['manual/index'].replace(`href="${asset.href}"`, 'href="#removed"');
    assert.throws(() => checkReleaseState('published', pages, headers), /published download is missing/);
  }
});

test('published macOS notice discloses the floor and keeps a specific verified-download route', () => {
  for (const removal of ['macOS 12 或更新版本', 'SHA256SUMS', `href="${lastRustReleaseUrl}"`]) {
    const pages = fixture('published');
    pages['manual/index'] = pages['manual/index'].replace(macosNotice, macosNotice.replace(removal, 'removed'));
    assert.throws(() => checkReleaseState('published', pages, headers), /macOS floor and exact Rust fallback/);
  }
  const pages = fixture('published');
  pages.index = pages.index.replace(macosLink, '');
  assert.throws(() => checkReleaseState('published', pages, headers), /macOS floor and exact Rust fallback/);
});

test('candidate manual does not expose the published macOS fallback', () => {
  const pages = fixture('candidate');
  pages['manual/index'] += macosNotice.replace(lastRustReleaseUrl, releasesUrl);
  assert.throws(() => checkReleaseState('candidate', pages, headers), /published macOS fallback/);
});

test('candidate pages never expose not-yet-published asset links', () => {
  for (const path of Object.keys(claims)) {
    for (const asset of releaseDownloads) {
      const pages = fixture('candidate');
      pages[path] += `<a href="${asset.href}">premature download</a>`;
      assert.throws(() => checkReleaseState('candidate', pages, headers), /unpublished asset download/);
    }
  }
});

test('current coordinates differ from the immutable Rust fallback', () => {
  const metadata = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
  assert.equal(releaseVersion, `v${metadata.version}`);
  assert.equal(lastRustReleaseUrl, 'https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.4.0');
  assert.notEqual(tagUrl, lastRustReleaseUrl);
});


test('Native AOT adds paired assets without renaming historical standalone downloads', () => {
  const old = downloadsForVersion('v0.4.0');
  assert.equal(old.length, 7);
  assert.ok(old.every((asset) => !asset.name.includes('-split-')));
  assert.equal(releaseDownloads.filter((asset) => asset.name.includes('-split-')).length, 5);
  for (const asset of old.filter((asset) => asset.name.startsWith('amail-v'))) {
    assert.ok(releaseDownloads.some((current) => current.name === asset.name.replace('v0.4.0', releaseVersion)));
  }
  assert.ok(releaseDownloads.slice(0, 5).every((asset) => asset.name.includes('-split-')));
  assert.equal(downloadsForVersion('v0.5.0').length, 12);
  assert.equal(downloadsForVersion('v1.0.0').length, 12);
});
