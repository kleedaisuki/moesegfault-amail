//! Local redacted operation journal / 本地脱敏操作日志。

use anyhow::Result;
use rand::RngCore;
use rusqlite::{params, Connection, TransactionBehavior};
use serde::Serialize;
use std::{
    cell::Cell,
    sync::{mpsc, OnceLock},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use crate::{config::Runtime, local_store};
mod capability;
mod delivery;
mod upload;

thread_local! {
    static REQUEST_ENABLED: Cell<Option<bool>> = const { Cell::new(None) };
}

pub fn set_enabled(value: bool) {
    REQUEST_ENABLED.with(|enabled| enabled.set(Some(value)));
}

pub fn enabled() -> bool {
    REQUEST_ENABLED
        .with(|enabled| enabled.get())
        .unwrap_or_else(|| std::env::var("AMAIL_TELEMETRY").ok().as_deref() != Some("off"))
}

/// Legacy upload shape: never append fields rejected by older deployed servers.
/// Mail content and personal identity are excluded, not operational identifiers.
#[derive(Debug, Serialize)]
struct Event {
    operation: String,
    status: u16,
    duration_ms: u64,
    bytes_bucket: u64,
    trace_id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    span_id: Option<String>,
    correlation_id: Option<String>,
}

fn db(cfg: &Runtime) -> Result<Connection> {
    // A contended journal must not add the command-state store's 30-second wait.
    let mut conn = local_store::open(cfg, Duration::from_millis(250))?;
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY, operation TEXT NOT NULL, status INTEGER NOT NULL,
        duration_ms INTEGER NOT NULL, bytes_bucket INTEGER NOT NULL,
        trace_id TEXT NOT NULL, correlation_id TEXT, uploaded INTEGER NOT NULL DEFAULT 0,
        span_id TEXT, command_id TEXT, started_at_ms INTEGER, elapsed_ms INTEGER, phase TEXT, error_kind TEXT
    ); CREATE INDEX IF NOT EXISTS events_pending ON events(uploaded, id);
    CREATE TABLE IF NOT EXISTS journal_state (
        key TEXT PRIMARY KEY, value INTEGER NOT NULL
    );",
    )?;
    ensure_event_columns(&mut conn)?;
    delivery::schema(&conn)?;
    capability::schema(&conn)?;
    Ok(conn)
}

/// Required additive columns; older CLI versions share this database.
const EVENT_COLUMNS: [(&str, &str); 6] = [
    ("span_id", "ALTER TABLE events ADD COLUMN span_id TEXT"),
    (
        "command_id",
        "ALTER TABLE events ADD COLUMN command_id TEXT",
    ),
    (
        "started_at_ms",
        "ALTER TABLE events ADD COLUMN started_at_ms INTEGER",
    ),
    (
        "elapsed_ms",
        "ALTER TABLE events ADD COLUMN elapsed_ms INTEGER",
    ),
    ("phase", "ALTER TABLE events ADD COLUMN phase TEXT"),
    (
        "error_kind",
        "ALTER TABLE events ADD COLUMN error_kind TEXT",
    ),
];

/// Read the schema without reserving SQLite's single writer on normal opens.
fn event_column_names(conn: &Connection) -> Result<Vec<String>> {
    Ok(conn
        .prepare("PRAGMA table_info(events)")?
        .query_map([], |row| row.get::<_, String>(1))?
        .collect::<std::result::Result<Vec<_>, _>>()?)
}

/// Modern journals need only a read; legacy upgrades lock and recheck the schema.
/// The second check is essential: another CLI may migrate while we wait.
fn ensure_event_columns(conn: &mut Connection) -> Result<()> {
    let names = event_column_names(conn)?;
    if EVENT_COLUMNS
        .iter()
        .all(|(name, _)| names.iter().any(|column| column == name))
    {
        return Ok(());
    }
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let names = event_column_names(&tx)?;
    for (name, declaration) in EVENT_COLUMNS {
        if !names.iter().any(|column| column == name) {
            tx.execute(declaration, [])?;
        }
    }
    tx.commit()?;
    Ok(())
}

/// Prepare the diagnostic schema without taking ownership of auth/send tables.
pub fn init(cfg: &Runtime) -> Result<()> {
    if !enabled() {
        return Ok(());
    }
    let conn = db(cfg)?;
    let tx = delivery::transaction(&conn)?;
    delivery::prune(&tx)?;
    tx.commit()?;
    delivery::report(&conn)
}

/// Failure boundaries contain static labels only, never error messages or URLs.
#[derive(Clone, Copy, Debug)]
pub enum Phase {
    /// Credential acquisition failed before an HTTP request was sent.
    Auth,
    /// No HTTP response headers were received.
    Transport,
    /// Headers arrived but reading the complete body failed.
    ResponseBody,
    /// The HTTP exchange completed (including HTTP error responses).
    Complete,
}

impl Phase {
    /// Stable local journal value; this is not part of the legacy upload schema.
    fn as_str(self) -> &'static str {
        match self {
            Self::Auth => "auth",
            Self::Transport => "transport",
            Self::ResponseBody => "response_body",
            Self::Complete => "complete",
        }
    }
}

/// One HTTP attempt's causal identity and clocks, created before credential work.
/// Call finish exactly once at the observed boundary. No user data is stored here.
pub struct RequestSpan<'a> {
    cfg: &'a Runtime,
    operation: &'a str,
    trace_id: String,
    span_id: String,
    /// Explicit local relationship, not a W3C parent or uploadable identifier.
    command_id: Option<uuid::Uuid>,
    started_at_ms: Option<i64>,
    start: Instant,
    /// Header metadata remains in memory until the actual attempt clock is frozen.
    observation: Option<capability::Observation>,
}

impl<'a> RequestSpan<'a> {
    /// Start a request attempt with random W3C identifiers and both clock types.
    pub fn new(cfg: &'a Runtime, operation: &'a str) -> Self {
        Self::with_command(cfg, operation, None)
    }

    /// Link this local attempt to its command without changing trace propagation.
    pub fn with_command(
        cfg: &'a Runtime,
        operation: &'a str,
        command_id: Option<uuid::Uuid>,
    ) -> Self {
        let mut random = [0u8; 24];
        rand::thread_rng().fill_bytes(&mut random);
        let hex = |bytes: &[u8]| bytes.iter().map(|b| format!("{b:02x}")).collect();
        Self {
            cfg,
            operation,
            command_id,
            trace_id: hex(&random[..16]),
            span_id: hex(&random[16..]),
            started_at_ms: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .ok()
                .and_then(|value| i64::try_from(value.as_millis()).ok()),
            start: Instant::now(),
            observation: None,
        }
    }

    /// Propagate the same identity as the journaled HTTP attempt.
    pub fn traceparent(&self) -> String {
        format!("00-{}-{}-01", self.trace_id, self.span_id)
    }

    /// Observe complete HTTP headers without adding diagnostic SQLite latency to the exchange.
    pub(crate) fn observe_response(
        &mut self,
        headers: &reqwest::header::HeaderMap,
        response_url: &url::Url,
        status: u16,
    ) {
        self.observation = Some(capability::Observation::headers(
            self.cfg,
            headers,
            response_url,
            status,
        ));
    }

    /// Finish consumes the span to prevent two rows for one HTTP attempt.
    /// Status zero means no HTTP headers, not an invented provider error code.
    pub fn finish(
        self,
        status: u16,
        bytes: usize,
        correlation: Option<&str>,
        phase: Phase,
        error_kind: Option<&'static str>,
    ) {
        // Freeze at the observed attempt boundary, before SQLite opens or waits.
        let elapsed = self.start.elapsed().as_millis().min(i64::MAX as u128) as i64;
        if !enabled() {
            return;
        }
        let result = (|| -> Result<()> {
            let conn = db(self.cfg)?;
            self.insert(
                &conn,
                status,
                bytes,
                correlation,
                phase,
                error_kind,
                elapsed,
            )?;
            if let Some(observation) = self.observation {
                if let Err(error) = observation.store(&conn, self.cfg) {
                    report_loss("capability_update", &error);
                }
            }
            maybe_schedule_flush(self.cfg, &conn)
        })();
        if let Err(error) = result {
            report_loss("record_or_schedule", &error);
        }
    }

    /// Retain exact elapsed time locally; the old wire field keeps its old bound.
    fn insert(
        &self,
        conn: &Connection,
        status: u16,
        bytes: usize,
        correlation: Option<&str>,
        phase: Phase,
        error_kind: Option<&str>,
        elapsed: i64,
    ) -> Result<()> {
        // Message/archive sizes remain bucketed because they describe user data.
        let bucket = if bytes == 0 {
            0
        } else {
            1u64 << (usize::BITS - (bytes - 1).leading_zeros()).min(30)
        };
        let tx = delivery::transaction(conn)?;
        tx.execute("INSERT INTO events(operation,status,duration_ms,bytes_bucket,trace_id,span_id,correlation_id,
            started_at_ms,elapsed_ms,phase,error_kind,command_id) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)",
            params![self.operation, status, elapsed.min(120_000), bucket, self.trace_id,
                self.span_id, correlation, self.started_at_ms, elapsed, phase.as_str(), error_kind, self.command_id.map(|id| id.to_string())])?;
        delivery::prune(&tx)?;
        tx.commit()?;
        Ok(())
    }
}

/// Report lost diagnostics on stderr without changing the command's result.
/// Library error text can contain private paths, so retain structured codes only.
pub fn report_loss(stage: &str, error: &anyhow::Error) {
    if crate::machine::enabled() {
        crate::machine::event("diagnostic_unavailable", serde_json::json!({"stage":stage}));
        return;
    }
    if let Some(rusqlite::Error::SqliteFailure(code, _)) = error.downcast_ref::<rusqlite::Error>() {
        eprintln!(
            "amail: telemetry unavailable stage={stage} sqlite_code={:?} extended_code={}",
            code.code, code.extended_code
        );
    } else if let Some(error) = error.downcast_ref::<std::io::Error>() {
        eprintln!(
            "amail: telemetry unavailable stage={stage} io_kind={:?}",
            error.kind()
        );
    } else {
        eprintln!("amail: telemetry unavailable stage={stage}");
    }
}

struct Upload {
    cfg: Runtime,
    attempt_id: uuid::Uuid,
}

fn uploader() -> &'static std::result::Result<mpsc::SyncSender<Upload>, Option<i32>> {
    static UPLOADER: OnceLock<std::result::Result<mpsc::SyncSender<Upload>, Option<i32>>> =
        OnceLock::new();
    UPLOADER.get_or_init(|| {
        let (sender, receiver) = mpsc::sync_channel::<Upload>(1);
        std::thread::Builder::new()
            .name("amail-telemetry".into())
            .spawn(move || {
                for upload in receiver {
                    crate::session::clear();
                    crate::machine::enable(false);
                    set_enabled(true);
                    let _ = flush_pending(&upload.cfg, Some(&upload.attempt_id));
                    crate::session::clear();
                }
            })
            .map(|_| sender)
            .map_err(|error| error.raw_os_error())
    })
}

fn enqueue_flush(
    conn: &Connection,
    cfg: &Runtime,
    attempt_id: uuid::Uuid,
    sender: &mpsc::SyncSender<Upload>,
) -> Result<()> {
    let upload = Upload {
        cfg: cfg.clone(),
        attempt_id,
    };
    if sender.try_send(upload).is_err() {
        // Reuse the compatible pre-network admission-failure receipt. Pending
        // events remain untouched and can be selected by a later scheduled run.
        delivery::spawn_failed(conn, &attempt_id.to_string(), "spawn_io", None)?;
        anyhow::bail!("bounded telemetry uploader unavailable");
    }
    Ok(())
}

fn maybe_schedule_flush(cfg: &Runtime, conn: &Connection) -> Result<()> {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)?
        .as_secs() as i64;
    let tx = delivery::transaction(conn)?;
    let updated = tx.execute(
        "INSERT INTO journal_state(key,value) VALUES('last_flush',?1)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value < excluded.value-30",
        [now],
    )?;
    if updated == 0 {
        tx.commit()?;
        return Ok(());
    }
    let attempt_id = uuid::Uuid::new_v4();
    delivery::scheduled(&tx, &attempt_id.to_string())?;
    tx.commit()?;
    match uploader() {
        Ok(sender) => enqueue_flush(conn, cfg, attempt_id, sender),
        Err(os_code) => {
            delivery::spawn_failed(conn, &attempt_id.to_string(), "spawn_io", *os_code)?;
            anyhow::bail!("cannot start telemetry uploader");
        }
    }
}

/// Upload a bounded pending batch without entering the profile/session API.
pub fn flush_pending(cfg: &Runtime, attempt_id: Option<&uuid::Uuid>) -> Result<()> {
    if !enabled() {
        return Ok(());
    }
    upload::run(cfg, attempt_id)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[test]
    fn simultaneous_requests_keep_their_own_telemetry_preference() {
        use std::sync::{Arc, Barrier};
        let barrier = Arc::new(Barrier::new(3));
        let workers: Vec<_> = [false, true]
            .into_iter()
            .map(|preference| {
                let barrier = barrier.clone();
                std::thread::spawn(move || {
                    set_enabled(preference);
                    barrier.wait();
                    assert_eq!(enabled(), preference);
                })
            })
            .collect();
        barrier.wait();
        for worker in workers {
            worker.join().unwrap();
        }
    }

    /// A complete schema must not contend with an unrelated reserved writer.
    #[test]
    fn modern_schema_check_does_not_reserve_writer() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let temp = tempfile::tempdir_in(root).unwrap();
        let path = temp.path().join("telemetry.sqlite3");
        let mut writer = Connection::open(&path).unwrap();
        writer
            .execute_batch("CREATE TABLE events(id INTEGER PRIMARY KEY)")
            .unwrap();
        ensure_event_columns(&mut writer).unwrap();
        let _reserved = writer
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .unwrap();
        let mut reader = Connection::open(&path).unwrap();
        reader.busy_timeout(Duration::ZERO).unwrap();
        ensure_event_columns(&mut reader).unwrap();
    }

    /// Same-file legacy/current comparison, excluding file creation and migration.
    #[test]
    #[ignore = "opt-in hosted release performance measurement"]
    fn performance_microbench_schema() {
        assert!(!cfg!(debug_assertions), "microbench requires --release");
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let temp = tempfile::tempdir_in(root).unwrap();
        let mut conn = Connection::open(temp.path().join("telemetry.sqlite3")).unwrap();
        conn.execute_batch("CREATE TABLE events(id INTEGER PRIMARY KEY)")
            .unwrap();
        ensure_event_columns(&mut conn).unwrap();
        crate::performance::measure("telemetry_schema_legacy_writer", 128, || {
            let tx = conn
                .transaction_with_behavior(TransactionBehavior::Immediate)
                .unwrap();
            std::hint::black_box(event_column_names(&tx).unwrap());
            tx.commit().unwrap();
        });
        crate::performance::measure("telemetry_schema_read_fast_path", 128, || {
            ensure_event_columns(std::hint::black_box(&mut conn)).unwrap();
        });
    }

    /// Saturation/disconnection is definite before I/O and never consumes pending events.
    #[test]
    fn bounded_uploader_admission_failure_is_durable_and_preserves_pending_events() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let home = tempfile::tempdir_in(root).unwrap();
        let cfg = config(home.path());
        let conn = db(&cfg).unwrap();
        conn.execute(
            "INSERT INTO events(operation,status,duration_ms,bytes_bucket,trace_id)
            VALUES('messages.list',200,7,0,'0123456789abcdef0123456789abcdef')",
            [],
        )
        .unwrap();
        let (sender, receiver) = mpsc::sync_channel(1);
        let mut receiver = Some(receiver);
        let first = uuid::Uuid::new_v4();
        delivery::scheduled(&conn, &first.to_string()).unwrap();
        enqueue_flush(&conn, &cfg, first, &sender).unwrap();
        for disconnect in [false, true] {
            if disconnect {
                drop(receiver.take());
            }
            let id = uuid::Uuid::new_v4();
            delivery::scheduled(&conn, &id.to_string()).unwrap();
            assert!(enqueue_flush(&conn, &cfg, id, &sender).is_err());
            let row: (String, String, Option<i32>, Option<i64>, Option<i64>) = conn.query_row(
            "SELECT outcome,error_kind,os_error_code,started_at_ms,elapsed_ms FROM journal_upload", [],
            |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?))).unwrap();
            assert_eq!((row.0.as_str(), row.1.as_str()), ("failed", "spawn_io"));
            assert_eq!((row.2, row.3, row.4), (None, None, None));
            assert_eq!(
                conn.query_row("SELECT COUNT(*) FROM events WHERE uploaded=0", [], |r| r
                    .get::<_, i64>(0))
                    .unwrap(),
                1
            );
            assert_eq!(
                conn.query_row("SELECT COUNT(*) FROM events", [], |r| r.get::<_, i64>(0))
                    .unwrap(),
                1
            );
        }
        assert_eq!(
            conn.query_row("SELECT upload_failed FROM journal_health", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            2
        );
    }

    /// Synthetic configuration never opens the real user credential store.
    pub(crate) fn config(home: &std::path::Path) -> Runtime {
        Runtime {
            yolo: false,
            daemon: Default::default(),
            home: home.to_owned(),
            api_base: "https://mail.example.test".into(),
            issuer: "https://identity.example.test".into(),
            client_id: "synthetic".into(),
            redirect_uri: "http://127.0.0.1/callback".into(),
        }
    }

    /// Existing rows must survive the additive span-ID migration unchanged.
    #[test]
    fn upgrades_legacy_journal_without_losing_rows() {
        let mut conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, trace_id TEXT NOT NULL);
             INSERT INTO events(trace_id) VALUES('0123456789abcdef0123456789abcdef');",
        )
        .unwrap();
        ensure_event_columns(&mut conn).unwrap();
        ensure_event_columns(&mut conn).unwrap();
        let row: (String, Option<String>, Option<i64>, Option<i64>) = conn
            .query_row(
                "SELECT trace_id,span_id,started_at_ms,elapsed_ms FROM events",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            )
            .unwrap();
        assert_eq!(row.0, "0123456789abcdef0123456789abcdef");
        assert_eq!(row.1, None);
        assert_eq!(row.2, None);
        assert_eq!(row.3, None);
    }

    /// Two old-CLI processes must not race into a duplicate-column startup failure.
    #[test]
    fn concurrent_legacy_upgrade_is_idempotent() {
        use std::sync::{Arc, Barrier};

        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let temp = tempfile::tempdir_in(root).unwrap();
        let path = temp.path().join("telemetry.sqlite3");
        Connection::open(&path)
            .unwrap()
            .execute_batch("CREATE TABLE events (id INTEGER PRIMARY KEY, trace_id TEXT NOT NULL)")
            .unwrap();

        let barrier = Arc::new(Barrier::new(3));
        let workers: Vec<_> = (0..2)
            .map(|_| {
                let path = path.clone();
                let barrier = barrier.clone();
                std::thread::spawn(move || {
                    let mut conn = Connection::open(path).unwrap();
                    conn.busy_timeout(Duration::from_secs(5)).unwrap();
                    barrier.wait();
                    ensure_event_columns(&mut conn).unwrap();
                })
            })
            .collect();
        barrier.wait();
        for worker in workers {
            worker.join().unwrap();
        }
        let conn = Connection::open(path).unwrap();
        let names: Vec<String> = conn
            .prepare("PRAGMA table_info(events)")
            .unwrap()
            .query_map([], |row| row.get(1))
            .unwrap()
            .collect::<std::result::Result<_, _>>()
            .unwrap();
        for column in [
            "span_id",
            "command_id",
            "started_at_ms",
            "elapsed_ms",
            "phase",
            "error_kind",
        ] {
            assert_eq!(names.iter().filter(|name| *name == column).count(), 1);
        }
    }

    /// Exact local clocks and observed failure phase do not change legacy wire fields.
    #[test]
    fn records_exact_time_and_phase_with_matching_trace_identity() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let temp = tempfile::tempdir_in(root).unwrap();
        let cfg = config(temp.path());
        let conn = db(&cfg).unwrap();
        let mut span = RequestSpan::new(&cfg, "messages.list");
        span.start -= Duration::from_secs(121);
        let parent = span.traceparent();
        let elapsed = span.start.elapsed().as_millis() as i64;
        span.insert(
            &conn,
            200,
            0,
            None,
            Phase::ResponseBody,
            Some("decode"),
            elapsed,
        )
        .unwrap();
        let row: (i64, i64, i64, String, String, String, String) = conn.query_row(
            "SELECT started_at_ms,elapsed_ms,duration_ms,phase,error_kind,trace_id,span_id FROM events",
            [], |row| Ok((row.get(0)?,row.get(1)?,row.get(2)?,row.get(3)?,row.get(4)?,row.get(5)?,row.get(6)?))
        ).unwrap();
        assert!(row.0 > 0);
        assert!(row.1 >= 121_000);
        assert_eq!(row.2, 120_000);
        assert_eq!(row.3, "response_body");
        assert_eq!(row.4, "decode");
        assert_eq!(parent, format!("00-{}-{}-01", row.5, row.6));
    }

    /// Multiple attempts share only an explicit local command UUID; wire stays unchanged.
    #[test]
    fn command_link_is_local_and_attempt_traces_remain_independent() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let home = tempfile::tempdir_in(root).unwrap();
        let cfg = config(home.path());
        let conn = db(&cfg).unwrap();
        let command_id = uuid::Uuid::new_v4();
        for _ in 0..2 {
            RequestSpan::with_command(&cfg, "messages.list", Some(command_id))
                .insert(&conn, 200, 0, None, Phase::Complete, None, 1)
                .unwrap();
        }
        RequestSpan::new(&cfg, "messages.list")
            .insert(&conn, 200, 0, None, Phase::Complete, None, 1)
            .unwrap();
        let counts: (i64, i64, i64) = conn
            .query_row(
                "SELECT COUNT(*),COUNT(DISTINCT trace_id),COUNT(DISTINCT span_id) FROM events",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .unwrap();
        assert_eq!(counts, (3, 3, 3));
        assert_eq!(
            conn.query_row(
                "SELECT COUNT(*) FROM events WHERE command_id=?1",
                [command_id.to_string()],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
            2
        );
        assert_eq!(
            conn.query_row(
                "SELECT COUNT(*) FROM events WHERE command_id IS NULL",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
            1
        );
        let event = Event {
            operation: "messages.list".into(),
            status: 200,
            duration_ms: 1,
            bytes_bucket: 0,
            trace_id: "0123456789abcdef0123456789abcdef".into(),
            span_id: None,
            correlation_id: None,
        };
        let wire = serde_json::to_string(&event).unwrap();
        assert!(!wire.contains("command_id"));
        assert!(!wire.contains(&command_id.to_string()));
    }

    /// Persistence latency cannot inflate the elapsed time captured at completion.
    #[test]
    fn journal_uses_frozen_attempt_duration_not_persistence_time() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.temp");
        std::fs::create_dir_all(&root).unwrap();
        let temp = tempfile::tempdir_in(root).unwrap();
        let cfg = config(temp.path());
        let conn = db(&cfg).unwrap();
        let mut span = RequestSpan::new(&cfg, "messages.list");
        // Model time spent opening/waiting for diagnostics after a 7ms exchange.
        // No scheduler sleep or timing tolerance is required for this invariant.
        span.start -= Duration::from_secs(20);
        span.insert(&conn, 200, 0, None, Phase::Complete, None, 7)
            .unwrap();
        let recorded: (i64, i64) = conn
            .query_row("SELECT elapsed_ms,duration_ms FROM events", [], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .unwrap();
        assert_eq!(recorded, (7, 7));
    }

    /// Older upload rows omit span_id instead of inventing a parent.
    #[test]
    fn legacy_upload_shape_is_unchanged() {
        let event = Event {
            operation: "messages.list".into(),
            status: 200,
            duration_ms: 1,
            bytes_bucket: 0,
            trace_id: "0123456789abcdef0123456789abcdef".into(),
            span_id: None,
            correlation_id: None,
        };
        let encoded = serde_json::to_value(event).unwrap();
        assert!(encoded.get("span_id").is_none());
        let current = Event {
            operation: "messages.list".into(),
            status: 200,
            duration_ms: 1,
            bytes_bucket: 0,
            trace_id: "0123456789abcdef0123456789abcdef".into(),
            span_id: Some("0123456789abcdef".into()),
            correlation_id: None,
        };
        assert_eq!(
            serde_json::to_value(current).unwrap()["span_id"],
            "0123456789abcdef"
        );
    }
}
