ALTER TABLE mail_profiles ADD COLUMN kind TEXT NOT NULL DEFAULT 'profile'
    CHECK (kind IN ('profile','lease'));

-- Legacy profiles keep session-bound expirations; new holders renew each mailbox independently.
ALTER TABLE mailbox_leases ADD COLUMN lease_expires_at INTEGER;
CREATE INDEX mailbox_leases_expiry ON mailbox_leases(lease_expires_at) WHERE lease_expires_at IS NOT NULL;

ALTER TABLE search_jobs ADD COLUMN lease_mailboxes TEXT;
