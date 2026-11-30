/** Verify every rendered route has the selected release state and its own links. */
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { candidateServiceNotice as serviceNotice, lastRustReleaseUrl, releaseDownloads, releaseVersion, releaseTagUrl as tagUrl } from '../src/releaseDownloads.mjs';

const releasesUrl = 'https://github.com/kleedaisuki/moesegfault-amail/releases';
const macOSNotice = /<aside\b[^>]*\bid="macos-download-compatibility"[^>]*>([\s\S]*?)<\/aside>/;
const pages = [
  { path: 'index', label: 'home', candidate: `${releaseVersion} 尚未发布`, published: `${releaseVersion} 已发布` },
  { path: 'manual/index', label: 'manual', candidate: `${releaseVersion} 尚未开放下载`, published: `${releaseVersion} 已发布` },
  { path: 'changelog/index', label: 'changelog', candidate: `${releaseVersion} 仍在验收`, published: `${releaseVersion} 已正式发布` },
];

/** Verify public release identity and the complete expected download inventory. */
export function checkPublishedRelease(release) {
  if (release.tag_name !== releaseVersion || release.draft !== false || release.prerelease !== false ||
      !release.published_at || release.html_url !== tagUrl) {
    throw new Error(`Expected the nondraft, nonprerelease published ${releaseVersion} Release`);
  }
  const expected = new Set(releaseDownloads.map((asset) => asset.name));
  if (!Array.isArray(release.assets) || release.assets.length !== expected.size ||
      release.assets.some((asset) => !expected.has(asset.name))) {
    throw new Error('Published Release asset inventory differs from the exact current-version public assets');
  }
  for (const asset of releaseDownloads) {
    const matching = release.assets.filter((item) => item.name === asset.name);
    if (matching.length !== 1 || matching[0].browser_download_url !== asset.href || matching[0].size <= 0) {
      throw new Error(`Published Release asset is missing or invalid: ${asset.name}`);
    }
  }
}

/** Match an actual anchor destination, not URL text elsewhere in the document. */
function hasHref(html, href) {
  const anchors = html.matchAll(/<a\b((?:[^>"']|"[^"]*"|'[^']*')*)>/g);
  for (const [, attributes] of anchors) {
    const parsed = attributes.matchAll(/\s+([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g);
    for (const [, name, doubleQuoted, singleQuoted, bare] of parsed) {
      if (name === 'href' && (doubleQuoted ?? singleQuoted ?? bare) === href) return true;
    }
  }
  return false;
}

/** Assert source-managed staging noindex never targets the production hostname. */
export function checkHeaders(headers) {
  const rules = headers.split(/\r?\n/).filter((line) => line.trim() && !line.trimStart().startsWith('#'));
  if (rules.length !== 2 || rules[0] !== 'https://amail-staging.moesegfault.dev/*' ||
      rules[1].trim() !== 'X-Robots-Tag: noindex, nofollow') {
    throw new Error('Expected a staging-only noindex header rule');
  }
}

/** Check each route independently so one page cannot mask another's stale copy. */
export function checkReleaseState(state, htmlByPath, headers) {
  if (state !== 'candidate' && state !== 'published') {
    throw new Error('Usage: node scripts/check-release-state.mjs candidate|published');
  }
  checkHeaders(headers);

  for (const page of pages) {
    const html = htmlByPath[page.path];
    if (typeof html !== 'string') throw new Error(`${page.label}: rendered HTML is missing`);
    if (!hasHref(html, '/manual/') || !hasHref(html, '/changelog/')) {
      throw new Error(`${page.label}: required three-page navigation is missing`);
    }
    if (/noindex/i.test(html)) {
      throw new Error(`${page.label}: HTML noindex must be controlled by staging headers only`);
    }
    if (!html.includes(page[state]) || html.includes(page[state === 'candidate' ? 'published' : 'candidate'])) {
      throw new Error(`${page.label}: incorrect ${state} release copy`);
    }
    if ((state === 'candidate') !== html.includes(serviceNotice)) {
      throw new Error(`${page.label}: incorrect candidate service-availability boundary`);
    }
    // A historical fallback is not the current release's publication evidence.
    if (state === 'published' && !hasHref(html.replace(macOSNotice, ''), tagUrl)) {
      throw new Error(`${page.label}: exact ${releaseVersion} Release link is missing`);
    }
    if (state === 'candidate' && hasHref(html, tagUrl)) {
      throw new Error(`${page.label}: unpublished ${releaseVersion} Release link is present`);
    }
    for (const asset of releaseDownloads) {
      if (state === 'candidate' && hasHref(html, asset.href)) {
        throw new Error(`${page.label}: unpublished asset download is present`);
      }
      if (state === 'published' && page.label === 'manual' && !hasHref(html, asset.href)) {
        throw new Error(`manual: published download is missing: ${asset.name}`);
      }
    }
    if (state === 'candidate' && page.path !== 'index' && !hasHref(html, releasesUrl)) {
      throw new Error(`${page.label}: generic candidate Releases link is missing`);
    }
  }
  if (!htmlByPath['manual/index'].includes('aria-label="用户手册目录"') ||
      !htmlByPath['changelog/index'].includes('aria-label="更新日志目录"')) {
    throw new Error('Manual or changelog table of contents is missing');
  }
  const compat = htmlByPath['manual/index'].match(macOSNotice);
  const compatibilityLink = hasHref(htmlByPath.index, '/manual/#macos-download-compatibility');
  if (state === 'published') {
    if (!compat || !compat[1].includes('macOS 12 或更新版本') || !compat[1].includes('sw_vers -productVersion') ||
        !compat[1].includes('SHA256SUMS') || !hasHref(compat[1], lastRustReleaseUrl) || !compatibilityLink) {
      throw new Error('Published downloads must disclose the Native AOT macOS floor and exact Rust fallback');
    }
  } else if (compat || compatibilityLink) {
    throw new Error('Candidate pages cannot expose the published macOS fallback');
  }
  const changelog = htmlByPath['changelog/index'];
  if (!changelog.includes(`id="${releaseVersion}"`) || !hasHref(changelog, `#${releaseVersion}`)) {
    throw new Error(`Current ${releaseVersion} changelog entry and TOC must exist in both states`);
  }
  if (!changelog.includes('id="v0.4.0"') || !hasHref(changelog, '#v0.4.0')) {
    throw new Error('Historical v0.4.0 changelog entry and TOC must remain');
  }
  if (!changelog.includes('id="v0.1.0"') || !hasHref(changelog, '#v0.1.0')) {
    throw new Error('Historical v0.1.0 changelog entry and TOC must remain');
  }
  if (!changelog.includes('id="v0.2.0"') || !hasHref(changelog, '#v0.2.0')) {
    throw new Error('Historical v0.2.0 changelog entry and TOC must remain');
  }
  if (!changelog.includes('id="v0.3.0"') || !hasHref(changelog, '#v0.3.0')) {
    throw new Error('Historical v0.3.0 changelog entry and TOC must remain');
  }
  if (!changelog.includes('id="v0.3.1"') || !hasHref(changelog, '#v0.3.1')) {
    throw new Error('Historical v0.3.1 changelog entry and TOC must remain');
  }
  if (!changelog.includes('id="v0.3.2"') || !hasHref(changelog, '#v0.3.2')) {
    throw new Error('Historical v0.3.2 changelog entry and TOC must remain');
  }
  if (!changelog.includes('id="v0.3.3"') || !hasHref(changelog, '#v0.3.3')) {
    throw new Error('Historical v0.3.3 changelog entry and TOC must remain');
  }
  if (state === 'published' && (/staging 候选|候选记录日期/.test(changelog) || changelog.includes(`${releaseVersion} 尚未`))) {
    throw new Error('Published changelog must not retain current candidate claims');
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const state = process.argv[2];
  if (state !== 'candidate' && state !== 'published') {
    throw new Error('Usage: node scripts/check-release-state.mjs candidate|published');
  }
  const htmlByPath = Object.fromEntries(pages.map(({ path }) => [
    path,
    readFileSync(new URL(`../dist/${path}.html`, import.meta.url), 'utf8'),
  ]));
  checkReleaseState(state, htmlByPath, readFileSync(new URL('../public/_headers', import.meta.url), 'utf8'));
  console.log(`release_site_state=${state} pages=3 toc=2`);
}
