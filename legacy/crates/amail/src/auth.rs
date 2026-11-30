//! Native PKCE/device OIDC login, protected credentials, and rotating refresh.

use crate::{
    command_journal::{self, Phase, Span},
    config::Runtime,
    local_store,
};
use anyhow::{bail, ensure, Context, Result};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use chacha20poly1305::{
    aead::{Aead, KeyInit, Payload},
    ChaCha20Poly1305, Nonce,
};
use fs2::FileExt;
use jsonwebtoken::{decode, decode_header, jwk::Jwk, Algorithm, DecodingKey, Validation};
use rand::RngCore;
use reqwest::blocking::Client;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    io::{Read, Write},
    net::TcpListener,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

/// Pinned issuer discovery result / 固定签发者的发现结果。
#[derive(Debug, Deserialize)]
struct Discovery {
    issuer: String,
    authorization_endpoint: String,
    token_endpoint: String,
    jwks_uri: String,
    revocation_endpoint: Option<String>,
    device_authorization_endpoint: Option<String>,
    #[serde(default)]
    grant_types_supported: Vec<String>,
    #[serde(default)]
    authorization_response_iss_parameter_supported: bool,
    #[serde(default)]
    code_challenge_methods_supported: Vec<String>,
}

/// Stored tokens; never print or send to telemetry / 存储的令牌，不输出、不遥测。
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Tokens {
    /// Short-lived bearer for the mail API / 邮件 API 的短期 Bearer 令牌。
    pub access_token: String,
    /// Rotating refresh credential, never logged / 旋转刷新凭据，绝不记录日志。
    pub refresh_token: Option<String>,
    /// Validated ID token retained only for session context / 已校验、仅用于会话上下文的 ID 令牌。
    pub id_token: Option<String>,
    /// Unix expiration time / Unix 过期时间。
    pub expires_at: u64,
    /// Pairwise issuer subject, private to credential store / 签发者成对主体，仅保存在凭据存储中。
    pub subject: String,
}

#[derive(Debug, Deserialize)]
struct TokenReply {
    access_token: String,
    refresh_token: Option<String>,
    id_token: Option<String>,
    expires_in: u64,
    token_type: String,
}

#[derive(Debug, Deserialize)]
struct IdClaims {
    sub: String,
    nonce: Option<String>,
    iat: u64,
    token_use: String,
}

/// Observe the complete JSON dependency without logging URLs, payloads or tokens.
/// The status captured at headers survives a later JSON/body read error.
fn identity_json<T: serde::de::DeserializeOwned>(
    cfg: &Runtime,
    phase: Phase,
    request: reqwest::blocking::RequestBuilder,
) -> std::result::Result<T, reqwest::Error> {
    let span = Span::start(phase);
    let mut status = None;
    let result = request.send().and_then(|response| {
        status = Some(response.status().as_u16());
        response.error_for_status()?.json()
    });
    span.finish(
        cfg,
        result.is_ok(),
        status,
        result.as_ref().err().map(command_journal::dependency_code),
    );
    result
}

/// Fetch discovery and reject issuer drift or insecure endpoints.
fn discover(cfg: &Runtime, http: &Client) -> Result<Discovery> {
    let uri = format!("{}/.well-known/openid-configuration", cfg.issuer);
    let d: Discovery = identity_json(cfg, Phase::Discovery, http.get(uri))
        .context("Identity discovery must return JSON, not a login page")?;
    ensure!(d.issuer == cfg.issuer, "Identity issuer mismatch");
    for endpoint in [&d.authorization_endpoint, &d.token_endpoint, &d.jwks_uri] {
        ensure!(
            url::Url::parse(endpoint)?.scheme() == "https",
            "insecure Identity endpoint"
        );
    }
    Ok(d)
}

fn random_urlsafe(len: usize) -> String {
    let mut bytes = vec![0u8; len];
    rand::thread_rng().fill_bytes(&mut bytes);
    URL_SAFE_NO_PAD.encode(bytes)
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

/// Validate RS256 ID token signature, issuer, audience, time, kind, and nonce.
/// 校验 RS256 ID 令牌的签名、签发者、受众、时间、种类和 nonce。
fn validate_id(
    token: &str,
    expected_nonce: Option<&str>,
    cfg: &Runtime,
    d: &Discovery,
    http: &Client,
) -> Result<String> {
    let header = decode_header(token)?;
    ensure!(
        header.alg == Algorithm::RS256,
        "unexpected ID token algorithm"
    );
    let kid = header.kid.context("ID token missing kid")?;
    let jwks: Value = identity_json(cfg, Phase::Jwks, http.get(&d.jwks_uri))?;
    let keys = jwks["keys"].as_array().context("JWKS missing keys")?;
    let item = keys
        .iter()
        .find(|key| key["kid"].as_str() == Some(kid.as_str()))
        .context("ID token signing key not found")?;
    ensure!(item["kty"] == "RSA", "ID token JWK must be RSA");
    ensure!(
        item["use"].is_null() || item["use"] == "sig",
        "ID token JWK is not for signing"
    );
    ensure!(
        item["alg"].is_null() || item["alg"] == "RS256",
        "ID token JWK algorithm mismatch"
    );
    if let Some(ops) = item["key_ops"].as_array() {
        ensure!(
            ops.iter().any(|op| op == "verify"),
            "ID token JWK cannot verify"
        );
    }
    let jwk: Jwk = serde_json::from_value(item.clone())?;
    let key = DecodingKey::from_jwk(&jwk)?;
    let mut validation = Validation::new(Algorithm::RS256);
    validation.set_required_spec_claims(&["exp", "iss", "aud", "sub"]);
    validation.set_issuer(&[cfg.issuer.as_str()]);
    validation.set_audience(&[cfg.client_id.as_str()]);
    validation.leeway = 30;
    let claims = decode::<IdClaims>(token, &key, &validation)?.claims;
    ensure!(
        claims.token_use == "id",
        "access token supplied where ID token expected"
    );
    if let Some(nonce) = expected_nonce {
        ensure!(
            claims.nonce.as_deref() == Some(nonce),
            "OIDC nonce mismatch"
        );
    }
    ensure!(
        claims.iat <= now().saturating_add(30),
        "ID token issued in the future"
    );
    ensure!(!claims.sub.is_empty(), "ID token missing subject");
    Ok(claims.sub)
}

fn credential(cfg: &Runtime) -> Result<keyring::Entry> {
    keyring::Entry::new(
        "moesegfault-amail",
        &format!("{}|{}", cfg.issuer, cfg.client_id),
    )
    .context("opening platform credential store")
}

/// Keyring holds only a 32-byte key; SQLite stores an authenticated token ciphertext.
/// 钥匙串仅保留 32 字节密钥；SQLite 存储经过认证的令牌密文。
const KEY_PREFIX: &str = "amail:v2:";

/// Scope the local session by its fixed issuer and public client ID.
/// 以固定签发者和公开客户端 ID 限定本地会话。
fn session_key(cfg: &Runtime) -> String {
    format!("{}|{}", cfg.issuer, cfg.client_id)
}

/// Bind ciphertext authentication to the protocol version and OAuth client context.
/// 将密文认证绑定到协议版本与 OAuth 客户端上下文。
fn aad(cfg: &Runtime) -> Vec<u8> {
    format!("amail-auth-v2\0{}\0{}", cfg.issuer, cfg.client_id).into_bytes()
}

/// Open the credential-only database with a private file mode on Unix.
/// 打开仅存凭据的数据库，并在 Unix 上设置私有文件权限。
fn auth_db(cfg: &Runtime) -> Result<Connection> {
    let path = cfg.home.join("auth.sqlite3");
    let conn = Connection::open(&path)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
    }
    conn.busy_timeout(Duration::from_secs(30))?;
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS sessions (
        session_key TEXT PRIMARY KEY, nonce BLOB NOT NULL, ciphertext BLOB NOT NULL
    )",
    )?;
    Ok(conn)
}

/// Encrypt the complete token set with a fresh nonce and context-bound AAD.
/// 使用新随机数及绑定上下文的附加认证数据加密完整令牌集。
fn seal(tokens: &Tokens, key: &[u8; 32], cfg: &Runtime) -> Result<([u8; 12], Vec<u8>)> {
    let mut nonce = [0u8; 12];
    rand::thread_rng().fill_bytes(&mut nonce);
    let cipher = ChaCha20Poly1305::new_from_slice(key).expect("fixed 32-byte AEAD key");
    let plaintext = serde_json::to_vec(tokens)?;
    let ciphertext = cipher
        .encrypt(
            Nonce::from_slice(&nonce),
            Payload {
                msg: &plaintext,
                aad: &aad(cfg),
            },
        )
        .map_err(|_| anyhow::anyhow!("encrypting local OAuth session failed"))?;
    Ok((nonce, ciphertext))
}

/// Authenticate and decode one stored token set; reject wrong context or tampering.
/// 认证并解码存储的令牌集；拒绝上下文不匹配或数据篡改。
fn open(nonce: &[u8], ciphertext: &[u8], key: &[u8; 32], cfg: &Runtime) -> Result<Tokens> {
    ensure!(nonce.len() == 12, "local OAuth session nonce is invalid");
    let cipher = ChaCha20Poly1305::new_from_slice(key).expect("fixed 32-byte AEAD key");
    let plaintext = cipher
        .decrypt(
            Nonce::from_slice(nonce),
            Payload {
                msg: ciphertext,
                aad: &aad(cfg),
            },
        )
        .map_err(|_| anyhow::anyhow!("local OAuth session authentication failed"))?;
    serde_json::from_slice(&plaintext).context("local OAuth session is invalid")
}

/// Decode only the bounded v2 keyring form; `None` identifies a legacy JSON session.
/// 仅解码有界的 v2 钥匙串格式；`None` 表示旧版 JSON 会话。
fn parse_key(value: &str) -> Result<Option<[u8; 32]>> {
    let Some(encoded) = value.strip_prefix(KEY_PREFIX) else {
        return Ok(None);
    };
    let raw = URL_SAFE_NO_PAD
        .decode(encoded)
        .context("local OAuth key is invalid")?;
    let key: [u8; 32] = raw
        .try_into()
        .map_err(|_| anyhow::anyhow!("local OAuth key length is invalid"))?;
    Ok(Some(key))
}

/// Commit ciphertext before replacing a legacy keyring value; after migration, update atomically.
/// 替换旧钥匙串值前先提交密文；迁移后使用原子事务更新。
fn save(cfg: &Runtime, tokens: &Tokens) -> Result<()> {
    let entry = credential(cfg)?;
    let stored = match entry.get_password() {
        Ok(value) => Some(value),
        Err(keyring::Error::NoEntry) => None,
        Err(err) => return Err(err).context("platform credential store unavailable"),
    };
    let existing_key = stored.as_deref().map(parse_key).transpose()?.flatten();
    let key = existing_key.unwrap_or_else(|| {
        let mut key = [0u8; 32];
        rand::thread_rng().fill_bytes(&mut key);
        key
    });
    let (nonce, ciphertext) = seal(tokens, &key, cfg)?;
    let mut conn = auth_db(cfg)?;
    let tx = conn.transaction()?;
    tx.execute(
        "INSERT INTO sessions(session_key,nonce,ciphertext) VALUES(?1,?2,?3)
        ON CONFLICT(session_key) DO UPDATE SET nonce=excluded.nonce,ciphertext=excluded.ciphertext",
        params![session_key(cfg), nonce.as_slice(), ciphertext],
    )?;
    tx.commit()?;
    if existing_key.is_none() {
        entry.set_password(&format!("{KEY_PREFIX}{}", URL_SAFE_NO_PAD.encode(key)))?;
    }
    Ok(())
}

fn clear(cfg: &Runtime) -> Result<()> {
    // Always attempt both halves: deleting either one makes the remaining half unusable.
    // 始终尝试清除两部分：删除任一部分都会使另一部分无法使用。
    let keyring_result = (|| -> Result<()> {
        match credential(cfg)?.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(err) => Err(err).context("clearing platform credential"),
        }
    })();
    let db_result = auth_db(cfg)?.execute(
        "DELETE FROM sessions WHERE session_key=?1",
        [session_key(cfg)],
    );
    db_result.context("clearing encrypted OAuth session")?;
    keyring_result?;
    Ok(())
}

/// Cross-process token mutation lock / 跨进程令牌变更锁。
fn token_lock(cfg: &Runtime) -> Result<std::fs::File> {
    let file = std::fs::OpenOptions::new()
        .create(true)
        .read(true)
        .write(true)
        .open(cfg.home.join("refresh.lock"))?;
    file.lock_exclusive()?;
    Ok(file)
}

/// Read the bounded HTTP request line across arbitrary TCP fragmentation.
/// 跨任意 TCP 分片读取有界的 HTTP 请求行。
fn request_line(reader: &mut impl Read) -> Result<String> {
    let mut buf = [0u8; 8192];
    let mut used = 0;
    loop {
        ensure!(used < buf.len(), "callback request line too long");
        let size = reader.read(&mut buf[used..])?;
        ensure!(size > 0, "callback request line incomplete");
        used += size;
        if let Some(end) = buf[..used].windows(2).position(|bytes| bytes == b"\r\n") {
            return Ok(String::from_utf8_lossy(&buf[..end]).into_owned());
        }
    }
}

/// Load tokens from OS-protected credential storage / 从操作系统凭据存储读取令牌。
pub fn load(cfg: &Runtime) -> Result<Tokens> {
    status(cfg)?.context("not logged in; run `amail login`")
}

/// Distinguish a missing login from an unavailable platform credential store.
/// 区分尚未登录与操作系统凭据存储不可用。
pub fn status(cfg: &Runtime) -> Result<Option<Tokens>> {
    cfg.require_oauth()?;
    let value = match credential(cfg)?.get_password() {
        Ok(value) => value,
        Err(keyring::Error::NoEntry) => return Ok(None),
        Err(err) => return Err(err).context("platform credential store unavailable"),
    };
    if let Some(key) = parse_key(&value)? {
        let row: Option<(Vec<u8>, Vec<u8>)> = auth_db(cfg)?
            .query_row(
                "SELECT nonce,ciphertext FROM sessions WHERE session_key=?1",
                [session_key(cfg)],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        let (nonce, ciphertext) =
            row.context("encrypted OAuth session missing; run `amail login`")?;
        return open(&nonce, &ciphertext, &key, cfg).map(Some);
    }
    // Legacy v0.1 session: readable until the next successful refresh migrates it.
    // 旧版会话可读取，下一次成功刷新后迁移。
    serde_json::from_str(&value)
        .map(Some)
        .context("stored OAuth token set is invalid")
}

const DEVICE_GRANT: &str = "urn:ietf:params:oauth:grant-type:device_code";

#[derive(Deserialize)]
struct DeviceAuthorization {
    device_code: String,
    user_code: String,
    verification_uri: String,
    verification_uri_complete: Option<String>,
    expires_in: u64,
    #[serde(default = "default_poll_interval")]
    interval: u64,
}

fn default_poll_interval() -> u64 {
    5
}

#[derive(Debug, Deserialize)]
struct OAuthError {
    error: String,
}

struct OAuthFailure {
    error: String,
    status: u16,
    correlation_id: Option<String>,
}

impl OAuthFailure {
    fn into_error(self) -> anyhow::Error {
        crate::machine::Failure {
            code: "identity_oauth_error",
            next_action: if self.error == "access_denied" {
                "stop"
            } else {
                "login"
            },
            data: json!({"oauth_error": self.error, "http_status": self.status,
                "correlation_id": self.correlation_id}),
            message: format!(
                "Identity OAuth error: {} (HTTP {}, correlation ID: {})",
                self.error,
                self.status,
                self.correlation_id.as_deref().unwrap_or("unavailable")
            ),
        }
        .into()
    }
}

enum DeviceReply<T> {
    Success(T),
    OAuth(OAuthFailure),
}

/// OAuth pending and slow-down are protocol replies, not HTTP transport failures.
fn device_request<T: serde::de::DeserializeOwned>(
    cfg: &Runtime,
    request: reqwest::blocking::RequestBuilder,
) -> Result<DeviceReply<T>> {
    let span = Span::start(Phase::TokenExchange);
    let mut status = None;
    let result = (|| -> Result<DeviceReply<T>> {
        let response = request.send()?;
        let http_status = response.status();
        status = Some(http_status.as_u16());
        let correlation_id = response
            .headers()
            .get("x-moesegfault-correlation-id")
            .and_then(|value| value.to_str().ok())
            .map(str::to_owned);
        if http_status.is_success() {
            return Ok(DeviceReply::Success(response.json().with_context(
                || {
                    format!(
                        "Identity token response invalid (HTTP {}, correlation ID: {})",
                        http_status.as_u16(),
                        correlation_id.as_deref().unwrap_or("unavailable")
                    )
                },
            )?));
        }
        let status = http_status.as_u16();
        let failure: OAuthError = response.json().with_context(|| {
            format!(
                "Identity OAuth response invalid (HTTP {status}, correlation ID: {})",
                correlation_id.as_deref().unwrap_or("unavailable")
            )
        })?;
        Ok(DeviceReply::OAuth(OAuthFailure {
            error: failure.error,
            status,
            correlation_id,
        }))
    })();
    span.finish(
        cfg,
        matches!(&result, Ok(DeviceReply::Success(_))),
        status,
        result
            .as_ref()
            .err()
            .and_then(|error| error.downcast_ref::<reqwest::Error>())
            .map(command_journal::dependency_code)
            .or_else(|| matches!(&result, Ok(DeviceReply::OAuth(_))).then_some("http_status")),
    );
    result
}

/// Perform delegated human login without a callback listener or browser-local state.
pub fn login_device(cfg: &Runtime, no_browser: bool) -> Result<String> {
    cfg.require_oauth()?;
    let http = crate::http::client_builder()?
        .timeout(Duration::from_secs(20))
        .build()?;
    let d = discover(cfg, &http)?;
    ensure!(
        d.grant_types_supported
            .iter()
            .any(|grant| grant == DEVICE_GRANT),
        "Identity does not advertise device authorization"
    );
    let endpoint = d
        .device_authorization_endpoint
        .as_deref()
        .context("Identity discovery missing device authorization endpoint")?;
    ensure!(
        url::Url::parse(endpoint)?.scheme() == "https",
        "insecure device authorization endpoint"
    );
    let authorization: DeviceAuthorization = match device_request(
        cfg,
        http.post(endpoint).form(&[
            ("client_id", cfg.client_id.as_str()),
            ("scope", "openid profile offline_access"),
        ]),
    )? {
        DeviceReply::Success(value) => value,
        DeviceReply::OAuth(failure) => return Err(failure.into_error()),
    };
    let deadline = Instant::now()
        .checked_add(Duration::from_secs(authorization.expires_in))
        .context("invalid device authorization expiry")?;
    let verification_uri = url::Url::parse(&authorization.verification_uri)?;
    ensure!(
        verification_uri.scheme() == "https",
        "insecure device verification URI"
    );
    let complete = authorization
        .verification_uri_complete
        .as_deref()
        .map(url::Url::parse)
        .transpose()?;
    if let Some(complete) = &complete {
        ensure!(
            complete.scheme() == "https",
            "insecure device verification URI"
        );
    }
    println!(
        "{}",
        json!({"user_code": authorization.user_code,
        "verification_uri": verification_uri.as_str(),
        "verification_uri_complete": complete.as_ref().map(url::Url::as_str),
        "expires_in": authorization.expires_in,
        "interval": authorization.interval,
        "instruction": "Compare the code and application name with this login attempt. Only approve a code from your own terminal; opening the link does not approve it.",
        "next_action": "compare_code_and_application_then_approve_in_browser"})
    );
    if !crate::machine::enabled() {
        eprintln!("Open the verification page and compare the code and application name with this login attempt. Only approve a code from your own terminal; opening the link does not approve it.");
    }
    if !no_browser {
        let target = complete.as_ref().unwrap_or(&verification_uri);
        if webbrowser::open(target.as_str()).is_err() {
            if crate::machine::enabled() {
                crate::machine::event(
                    "device_browser_unavailable",
                    json!({"next_action": "open_verification_uri_manually"}),
                );
            } else {
                eprintln!(
                    "System browser unavailable; open the verification URI on another device."
                );
            }
        }
    }
    let reply = poll_device(cfg, &http, &d.token_endpoint, &authorization, deadline)?;
    finish_login(cfg, &d, &http, reply, None)
}

fn wait_device(interval: Duration, deadline: Instant) -> Result<()> {
    let next_poll = Instant::now()
        .checked_add(interval)
        .unwrap_or(deadline)
        .min(deadline);
    loop {
        crate::output::ensure_connected()?;
        let remaining = next_poll.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Ok(());
        }
        std::thread::sleep(remaining.min(Duration::from_millis(250)));
    }
}

fn poll_device(
    cfg: &Runtime,
    http: &Client,
    endpoint: &str,
    authorization: &DeviceAuthorization,
    deadline: Instant,
) -> Result<TokenReply> {
    let mut interval = Duration::from_secs(authorization.interval);
    loop {
        wait_device(interval, deadline)?;
        let remaining = deadline.saturating_duration_since(Instant::now());
        ensure!(
            !remaining.is_zero(),
            "device login expired; start a new login attempt"
        );
        crate::output::ensure_connected()?;
        let result = device_request(
            cfg,
            http.post(endpoint)
                .timeout(remaining.min(Duration::from_secs(20)))
                .form(&[
                    ("client_id", cfg.client_id.as_str()),
                    ("grant_type", DEVICE_GRANT),
                    ("device_code", authorization.device_code.as_str()),
                ]),
        );
        match result {
            Ok(DeviceReply::Success(reply)) => return Ok(reply),
            Ok(DeviceReply::OAuth(failure)) if failure.error == "authorization_pending" => {}
            Ok(DeviceReply::OAuth(failure)) if failure.error == "slow_down" => {
                interval = interval.saturating_add(Duration::from_secs(5));
            }
            Ok(DeviceReply::OAuth(failure)) => return Err(failure.into_error()),
            Err(error)
                if error
                    .downcast_ref::<reqwest::Error>()
                    .is_some_and(|error| error.is_timeout()) =>
            {
                interval = interval.max(Duration::from_secs(1)).saturating_mul(2);
            }
            Err(error) => return Err(error),
        }
    }
}

/// Perform single-use browser PKCE login on the exact registered loopback URI.
/// 在精确注册的回环 URI 上执行一次性浏览器 PKCE 登录。
pub fn login(cfg: &Runtime, no_browser: bool) -> Result<String> {
    cfg.require_callback()?;
    let http = crate::http::client_builder()?
        .timeout(Duration::from_secs(20))
        .build()?;
    let d = discover(cfg, &http)?;
    ensure!(
        d.code_challenge_methods_supported
            .iter()
            .any(|x| x == "S256"),
        "Identity does not advertise S256 PKCE"
    );
    ensure!(
        d.authorization_response_iss_parameter_supported,
        "Identity must advertise authorization-response issuer"
    );
    let mut redirect = url::Url::parse(&cfg.redirect_uri)?;
    let addr = format!("127.0.0.1:{}", redirect.port().unwrap_or(0));
    let listener = TcpListener::bind(&addr)
        .with_context(|| format!("cannot listen on registered redirect {addr}"))?;
    redirect
        .set_port(Some(listener.local_addr()?.port()))
        .map_err(|_| anyhow::anyhow!("invalid loopback port"))?;
    let redirect_uri = redirect.to_string();
    listener.set_nonblocking(true)?;
    let state = random_urlsafe(32);
    let nonce = random_urlsafe(32);
    let verifier = random_urlsafe(32);
    let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()));
    let mut auth_url = url::Url::parse(&d.authorization_endpoint)?;
    auth_url
        .query_pairs_mut()
        .append_pair("response_type", "code")
        .append_pair("client_id", &cfg.client_id)
        .append_pair("redirect_uri", &redirect_uri)
        .append_pair("scope", "openid profile offline_access")
        .append_pair("state", &state)
        .append_pair("nonce", &nonce)
        .append_pair("code_challenge", &challenge)
        .append_pair("code_challenge_method", "S256");
    if no_browser {
        println!("{}", auth_url);
    } else {
        webbrowser::open(auth_url.as_str()).context("opening system browser")?;
    }
    let started = Instant::now();
    let (code, mut callback) = loop {
        ensure!(
            started.elapsed() < Duration::from_secs(300),
            "login timed out"
        );
        match listener.accept() {
            Ok((mut stream, _)) => {
                stream.set_read_timeout(Some(Duration::from_secs(5)))?;
                let line = request_line(&mut stream);
                let result = (|| -> Result<String> {
                    let line = line?;
                    let mut parts = line.split_whitespace();
                    ensure!(parts.next() == Some("GET"), "invalid callback method");
                    let target = parts.next().context("callback target missing")?;
                    ensure!(
                        target.starts_with('/') && !target.starts_with("//"),
                        "invalid callback target"
                    );
                    let url = redirect.join(target)?;
                    ensure!(
                        url.origin() == redirect.origin(),
                        "callback origin mismatch"
                    );
                    ensure!(url.path() == "/callback", "invalid callback path");
                    let mut pairs = std::collections::HashMap::new();
                    for (key, value) in url.query_pairs() {
                        ensure!(
                            pairs.insert(key.into_owned(), value.into_owned()).is_none(),
                            "duplicate callback parameter"
                        );
                    }
                    ensure!(pairs.get("state") == Some(&state), "OIDC state mismatch");
                    ensure!(
                        pairs.get("iss") == Some(&cfg.issuer),
                        "authorization response issuer mismatch"
                    );
                    if let Some(error) = pairs.get("error") {
                        bail!("Identity denied login: {error}");
                    }
                    pairs
                        .get("code")
                        .cloned()
                        .context("authorization code missing")
                })();
                match result {
                    Ok(code) => break (code, stream),
                    Err(err) => {
                        let _ = callback_page(&mut stream, false);
                        return Err(err);
                    }
                }
            }
            Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(100))
            }
            Err(err) => return Err(err.into()),
        }
    };
    let result = (|| -> Result<String> {
        let reply: TokenReply = identity_json(
            cfg,
            Phase::TokenExchange,
            http.post(&d.token_endpoint).form(&[
                ("grant_type", "authorization_code"),
                ("client_id", cfg.client_id.as_str()),
                ("code", code.as_str()),
                ("redirect_uri", redirect_uri.as_str()),
                ("code_verifier", verifier.as_str()),
            ]),
        )?;
        finish_login(cfg, &d, &http, reply, Some(&nonce))
    })();
    let _ = callback_page(&mut callback, result.is_ok());
    result
}

/// Both grants establish the same protected session and rotating refresh lifecycle.
fn finish_login(
    cfg: &Runtime,
    d: &Discovery,
    http: &Client,
    reply: TokenReply,
    nonce: Option<&str>,
) -> Result<String> {
    ensure!(
        reply.token_type.eq_ignore_ascii_case("Bearer"),
        "unexpected token type"
    );
    let id = reply
        .id_token
        .as_deref()
        .context("Identity did not return ID token")?;
    let subject = validate_id(id, nonce, cfg, d, http)?;
    if nonce.is_none() {
        crate::output::ensure_connected()?;
    }
    let tokens = Tokens {
        access_token: reply.access_token,
        refresh_token: reply.refresh_token,
        id_token: reply.id_token,
        expires_at: now().saturating_add(reply.expires_in),
        subject: subject.clone(),
    };
    let _lock = token_lock(cfg)?;
    let conn = local_store::open(cfg, Duration::from_secs(30))?;
    conn.execute_batch("CREATE TABLE IF NOT EXISTS refresh_state (session_key TEXT PRIMARY KEY, in_progress INTEGER NOT NULL)")?;
    if nonce.is_none() {
        crate::output::ensure_connected()?;
    }
    conn.execute("INSERT INTO refresh_state(session_key,in_progress) VALUES(?1,0) ON CONFLICT(session_key) DO UPDATE SET in_progress=0", [session_key(cfg)])?;
    if nonce.is_none() {
        crate::output::ensure_connected()?;
    }
    save(cfg, &tokens)?;
    Ok(subject)
}

/// Render only a static no-store localhost result after persistence succeeds or fails.
/// 仅在持久化完成或失败后渲染静态、不可缓存的本地结果页。
fn callback_page(stream: &mut std::net::TcpStream, success: bool) -> Result<()> {
    let body = if success {
        include_str!("oauth_success.html")
    } else {
        include_str!("oauth_failure.html")
    };
    let status = if success { "200 OK" } else { "400 Bad Request" };
    let response = format!("HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store, max-age=0\r\nPragma: no-cache\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
    stream.write_all(response.as_bytes())?;
    stream.write_all(body.as_bytes())?;
    Ok(())
}

/// Refresh under an OS file lock plus durable crash marker to avoid replay.
/// 使用操作系统文件锁和持久崩溃标记刷新，避免重放。
pub fn access_token(cfg: &Runtime) -> Result<String> {
    let span = Span::start(Phase::AccessToken);
    let result = acquire_access_token(cfg);
    span.finish(cfg, result.is_ok(), None, None);
    result
}

/// Preserve serialized refresh and durable crash-marker semantics unchanged.
fn acquire_access_token(cfg: &Runtime) -> Result<String> {
    cfg.require_oauth()?;
    let _lock = token_lock(cfg)?;
    let conn = local_store::open(cfg, Duration::from_secs(30))?;
    conn.execute_batch("CREATE TABLE IF NOT EXISTS refresh_state (session_key TEXT PRIMARY KEY, in_progress INTEGER NOT NULL)")?;
    let key = format!("{}|{}", cfg.issuer, cfg.client_id);
    conn.execute(
        "INSERT OR IGNORE INTO refresh_state(session_key,in_progress) VALUES(?1,0)",
        [&key],
    )?;
    let in_progress: i64 = conn.query_row(
        "SELECT in_progress FROM refresh_state WHERE session_key=?1",
        [&key],
        |row| row.get(0),
    )?;
    if in_progress != 0 {
        // A prior process may have consumed the predecessor before crashing.
        // 先前进程可能在崩溃前消耗旧令牌。
        clear(cfg)?;
        conn.execute(
            "UPDATE refresh_state SET in_progress=0 WHERE session_key=?1",
            [&key],
        )?;
        bail!("previous refresh outcome unknown; local session cleared to prevent token-family replay");
    }
    let old = load(cfg)?;
    crate::session::validate_account(cfg, &old.subject)?;
    if old.expires_at > now().saturating_add(60) {
        return Ok(old.access_token);
    }
    let refresh = old
        .refresh_token
        .as_deref()
        .context("session expired; run `amail login`")?;
    let http = crate::http::client_builder()?
        .timeout(Duration::from_secs(20))
        .build()?;
    let d = discover(cfg, &http)?;
    conn.execute(
        "UPDATE refresh_state SET in_progress=1 WHERE session_key=?1",
        [&key],
    )?;
    let reply = identity_json::<TokenReply>(
        cfg,
        Phase::TokenRefresh,
        http.post(&d.token_endpoint).form(&[
            ("grant_type", "refresh_token"),
            ("client_id", cfg.client_id.as_str()),
            ("refresh_token", refresh),
        ]),
    );
    let reply = match reply {
        Ok(reply) => reply,
        Err(err) => {
            // Unknown refresh outcome is not retried: the predecessor might already be consumed.
            // 刷新结果不明时不重试：旧令牌可能已经被消耗。
            clear(cfg)?;
            conn.execute(
                "UPDATE refresh_state SET in_progress=0 WHERE session_key=?1",
                [&key],
            )?;
            bail!("refresh outcome unknown; local session cleared to prevent replay: {err}");
        }
    };
    ensure!(
        reply.token_type.eq_ignore_ascii_case("Bearer"),
        "unexpected refreshed token type"
    );
    let new = Tokens {
        access_token: reply.access_token,
        refresh_token: reply.refresh_token,
        // A refresh ID token has no original login nonce; keep the previously validated one.
        // 刷新得到的 ID 令牌没有原登录 nonce，因此保留此前已校验的令牌。
        id_token: old.id_token,
        expires_at: now().saturating_add(reply.expires_in),
        subject: old.subject,
    };
    save(cfg, &new)?;
    conn.execute(
        "UPDATE refresh_state SET in_progress=0 WHERE session_key=?1",
        [&key],
    )?;
    crate::session::validate_account(cfg, &new.subject)?;
    Ok(new.access_token)
}

/// Clear local tokens regardless of remote logout availability.
/// 无论远端登出是否可用，都清除本地令牌。
pub fn logout(cfg: &Runtime) -> Result<()> {
    cfg.require_oauth()?;
    let _lock = token_lock(cfg)?;
    // Revocation and local deletion are distinct; local safety wins if the network fails.
    // 撤销与本地删除相互独立；网络失败时仍优先保证本地安全。
    if let Ok(tokens) = load(cfg) {
        if let Some(refresh) = tokens.refresh_token {
            if let Ok(http) = crate::http::client_builder().and_then(|builder| {
                builder
                    .timeout(Duration::from_secs(8))
                    .build()
                    .map_err(Into::into)
            }) {
                if let Ok(d) = discover(cfg, &http) {
                    if let Some(endpoint) = d.revocation_endpoint {
                        let span = Span::start(Phase::Revocation);
                        let result = http
                            .post(endpoint)
                            .form(&[
                                ("token", refresh.as_str()),
                                ("token_type_hint", "refresh_token"),
                                ("client_id", cfg.client_id.as_str()),
                            ])
                            .send();
                        span.finish(
                            cfg,
                            result
                                .as_ref()
                                .is_ok_and(|response| response.status().is_success()),
                            result
                                .as_ref()
                                .ok()
                                .map(|response| response.status().as_u16()),
                            result
                                .as_ref()
                                .err()
                                .map(command_journal::dependency_code)
                                .or_else(|| {
                                    result
                                        .as_ref()
                                        .ok()
                                        .filter(|response| !response.status().is_success())
                                        .map(|_| "http_status")
                                }),
                        );
                    }
                }
            }
        }
    }
    clear(cfg)
}

#[cfg(test)]
mod journal_tests {
    use super::*;

    /// Feed one synthetic HTTP response to the real dependency helper on hosted CI.
    fn exchange(response: &'static str) -> (tempfile::TempDir, Runtime, Result<Value>) {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let home = tempfile::tempdir_in(root).unwrap();
        let cfg = Runtime {
            yolo: false,
            daemon: Default::default(),
            home: home.path().into(),
            api_base: "https://mail.example.test".into(),
            issuer: "https://identity.example.test".into(),
            client_id: String::new(),
            redirect_uri: String::new(),
        };
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let server = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = [0; 4096];
            let _ = socket.read(&mut request);
            socket.write_all(response.as_bytes()).unwrap();
        });
        let http = Client::builder()
            .timeout(Duration::from_secs(2))
            .build()
            .unwrap();
        let result =
            command_journal::run(&cfg, Some(command_journal::CommandKind::AuthLogin), || {
                Ok(identity_json::<Value>(
                    &cfg,
                    Phase::TokenExchange,
                    http.get(format!("http://{address}/synthetic-private-url")),
                )?)
            });
        server.join().unwrap();
        (home, cfg, result)
    }

    /// Success, HTTP failure, malformed and truncated bodies preserve exact headers.
    #[test]
    fn dependency_results_preserve_received_status_and_exclude_provider_text() {
        for (response, success, status, expected_code) in [
            ("HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}", true, 200, None),
            ("HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", false, 503, Some("http_status")),
            ("HTTP/1.1 200 OK\r\nContent-Length: 23\r\nConnection: close\r\n\r\nsynthetic-private-error", false, 200, Some("decode")),
            ("HTTP/1.1 200 OK\r\nContent-Length: 100\r\nConnection: close\r\n\r\n{", false, 200, Some("decode")),
        ] {
            let (_home, cfg, result) = exchange(response);
            assert_eq!(result.is_ok(), success);
            let conn = local_store::open(&cfg, Duration::from_millis(250)).unwrap();
            let actual = conn.query_row("SELECT outcome,http_status,dependency_code FROM command_spans WHERE phase='token_exchange'", [],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, u16>(1)?, r.get::<_, Option<String>>(2)?))).unwrap();
            assert_eq!(actual, (if success {"success"} else {"failure"}.into(), status, expected_code.map(str::to_owned)));
            let bytes = std::fs::read(cfg.home.join("telemetry.sqlite3")).unwrap();
            assert!(!String::from_utf8_lossy(&bytes).contains("synthetic-private"));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(issuer: &str) -> Runtime {
        Runtime {
            yolo: false,
            daemon: Default::default(),
            api_base: "https://mail.example.test".into(),
            issuer: issuer.into(),
            client_id: "amail-cli-test".into(),
            redirect_uri: "http://127.0.0.1/callback".into(),
            home: std::path::PathBuf::new(),
        }
    }

    fn tokens() -> Tokens {
        Tokens {
            access_token: "a".repeat(7000),
            refresh_token: Some("r".repeat(7000)),
            id_token: Some("i".repeat(7000)),
            expires_at: 42,
            subject: "private-subject".into(),
        }
    }

    fn device_server(replies: Vec<(u16, &'static str)>) -> (String, std::thread::JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let endpoint = format!("http://{}/token", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            for (status, body) in replies {
                let (mut socket, _) = listener.accept().unwrap();
                socket
                    .set_read_timeout(Some(Duration::from_secs(5)))
                    .unwrap();
                let mut request = Vec::new();
                let mut byte = [0];
                while !request.ends_with(b"\r\n\r\n") {
                    socket.read_exact(&mut byte).unwrap();
                    request.push(byte[0]);
                }
                let headers = String::from_utf8(request).unwrap();
                let length = headers
                    .lines()
                    .find_map(|line| {
                        let (name, value) = line.split_once(':')?;
                        name.eq_ignore_ascii_case("content-length")
                            .then(|| value.trim().parse::<usize>().unwrap())
                    })
                    .unwrap();
                let mut body_bytes = vec![0; length];
                socket.read_exact(&mut body_bytes).unwrap();
                let form: std::collections::HashMap<_, _> =
                    url::form_urlencoded::parse(&body_bytes)
                        .into_owned()
                        .collect();
                assert_eq!(form.get("grant_type").unwrap(), DEVICE_GRANT);
                assert_eq!(form.get("device_code").unwrap(), "private-device-code");
                assert!(!form.contains_key("redirect_uri"));
                assert!(!form.contains_key("code_verifier"));
                write!(socket, "HTTP/1.1 {status} Response\r\nContent-Type: application/json\r\nx-moesegfault-correlation-id: device-test-correlation\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).unwrap();
            }
        });
        (endpoint, server)
    }

    fn device_authorization() -> DeviceAuthorization {
        DeviceAuthorization {
            device_code: "private-device-code".into(),
            user_code: "ABCD-EFGH".into(),
            verification_uri: "https://login.example.test/device".into(),
            verification_uri_complete: None,
            expires_in: 600,
            interval: 1,
        }
    }

    #[test]
    fn device_wait_cancels_when_frontend_disconnects() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let frontend = std::net::TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (daemon, _) = listener.accept().unwrap();
        crate::output::install(daemon);
        drop(frontend);
        let started = Instant::now();
        let result = wait_device(Duration::from_secs(30), started + Duration::from_secs(60));
        let _ = crate::output::finish(0);
        assert!(started.elapsed() < Duration::from_secs(1));
        assert_eq!(
            crate::machine::error_record(&result.unwrap_err())["code"],
            "authorization_cancelled"
        );
    }

    #[test]
    fn device_poll_waits_before_first_request_and_accepts_pending_then_tokens() {
        let (endpoint, server) = device_server(vec![
            (400, r#"{"error":"authorization_pending"}"#),
            (
                200,
                r#"{"access_token":"access","refresh_token":"refresh","id_token":"id","expires_in":300,"token_type":"Bearer"}"#,
            ),
        ]);
        let cfg = config("https://identity.example.test");
        let started = Instant::now();
        let reply = poll_device(
            &cfg,
            &Client::new(),
            &endpoint,
            &device_authorization(),
            started + Duration::from_secs(5),
        )
        .unwrap();
        assert!(started.elapsed() >= Duration::from_secs(2));
        assert_eq!(reply.access_token, "access");
        server.join().unwrap();
    }

    #[test]
    fn device_poll_stops_on_denial_with_protocol_diagnostics() {
        let (endpoint, server) = device_server(vec![(400, r#"{"error":"access_denied"}"#)]);
        let error = poll_device(
            &config("https://identity.example.test"),
            &Client::new(),
            &endpoint,
            &device_authorization(),
            Instant::now() + Duration::from_secs(5),
        )
        .unwrap_err();
        let record = crate::machine::error_record(&error);
        assert_eq!(record["details"]["oauth_error"], "access_denied");
        assert_eq!(record["details"]["http_status"], 400);
        assert_eq!(
            record["details"]["correlation_id"],
            "device-test-correlation"
        );
        assert!(!record.to_string().contains("private-device-code"));
        server.join().unwrap();
    }

    #[test]
    fn device_poll_slow_down_never_polls_again_before_its_longer_interval() {
        let (endpoint, server) = device_server(vec![(400, r#"{"error":"slow_down"}"#)]);
        let error = poll_device(
            &config("https://identity.example.test"),
            &Client::new(),
            &endpoint,
            &device_authorization(),
            Instant::now() + Duration::from_secs(3),
        )
        .unwrap_err();
        assert!(error.to_string().contains("expired"));
        server.join().unwrap();
    }

    #[test]
    fn seal_round_trip_and_reject_tampering_or_wrong_context() {
        let cfg = config("https://identity.example.test");
        let key = [3u8; 32];
        let original = tokens();
        let (nonce, mut ciphertext) = seal(&original, &key, &cfg).unwrap();
        assert_eq!(
            open(&nonce, &ciphertext, &key, &cfg).unwrap().subject,
            original.subject
        );
        assert!(open(&nonce, &ciphertext, &[4u8; 32], &cfg).is_err());
        assert!(open(
            &nonce,
            &ciphertext,
            &key,
            &config("https://other.example.test")
        )
        .is_err());
        ciphertext[0] ^= 1;
        assert!(open(&nonce, &ciphertext, &key, &cfg).is_err());
    }

    #[test]
    fn callback_line_accepts_fragmentation_and_rejects_incomplete_or_oversize() {
        struct OneByte<'a>(&'a [u8]);
        impl Read for OneByte<'_> {
            fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
                if self.0.is_empty() {
                    return Ok(0);
                }
                buf[0] = self.0[0];
                self.0 = &self.0[1..];
                Ok(1)
            }
        }
        let mut split = OneByte(b"GET /callback?code=x HTTP/1.1\r\nHost: 127.0.0.1\r\n");
        assert_eq!(
            request_line(&mut split).unwrap(),
            "GET /callback?code=x HTTP/1.1"
        );
        assert!(request_line(&mut OneByte(b"GET /callback")).is_err());
        assert!(request_line(&mut OneByte(&vec![b'a'; 8193])).is_err());
    }
}
