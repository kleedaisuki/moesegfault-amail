import metadata from '../package.json' with { type: 'json' };

/** Current release coordinates; published links require the gated published build. */
export const releaseNumber = metadata.version;
export const releaseVersion = `v${releaseNumber}`;
export const candidateServiceNotice = `这是 ${releaseVersion} staging 候选版本说明，尚未发布，不表示邮件服务或发送已开放。`;
export const releaseTagUrl = `https://github.com/kleedaisuki/moesegfault-amail/releases/tag/${releaseVersion}`;
export const lastRustReleaseUrl = 'https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.4.0';

const platforms = [
  { label: 'Linux · Intel / AMD 64 位', target: 'x86_64-unknown-linux-gnu', suffix: '.tar.gz' },
  { label: 'Linux · ARM 64 位', target: 'aarch64-unknown-linux-gnu', suffix: '.tar.gz' },
  { label: 'Windows · Intel / AMD 64 位', target: 'x86_64-pc-windows-msvc', suffix: '.zip' },
  { label: 'macOS · Apple 芯片', target: 'aarch64-apple-darwin', suffix: '.tar.gz' },
  { label: 'macOS · Intel 芯片', target: 'x86_64-apple-darwin', suffix: '.tar.gz' },
];

export function hasSplitDownloads(version) {
  const [major, minor, patch] = version.replace(/^v/, '').split('.').map(Number);
  return major > 0 || minor > 4 || (minor === 4 && patch > 0);
}

/** Historical Rust releases retain their original seven-asset contract. */
export function downloadsForVersion(version) {
  const layouts = hasSplitDownloads(version) ? [
    { label: '双程序（推荐）', prefix: 'split-' },
    { label: '单文件（兼容安装）', prefix: '' },
  ] : [{ label: '', prefix: '' }];
  return [
    ...layouts.flatMap((layout) => platforms.map((platform) => ({
      label: `${platform.label}${layout.label ? ` · ${layout.label}` : ''}`,
      name: `amail-${version}-${layout.prefix}${platform.target}${platform.suffix}`,
    }))),
    { label: 'Agent Skill', name: `amail-agent-skill-${version}.zip` },
    { label: 'SHA-256 校验清单 · SHA256SUMS', name: 'SHA256SUMS' },
  ].map((asset) => ({
    ...asset,
    href: `https://github.com/kleedaisuki/moesegfault-amail/releases/download/${version}/${asset.name}`,
  }));
}

/** Exact public assets produced by the current tag release workflow. */
export const releaseDownloads = downloadsForVersion(releaseVersion);
