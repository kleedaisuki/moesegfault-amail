-- Observations belong to monitoring. Only explicit policy actions change holds.
DROP TRIGGER role_contact_health_failed_insert;
DROP TRIGGER role_contact_health_failed_update;

-- Keep the shared contract for deployed Workers, send control and release checks.
DROP VIEW direct_role_contact_ready;
CREATE VIEW direct_role_contact_ready AS
SELECT p.contract_id FROM role_contact_policy p
JOIN send_release_gates g ON g.id=1 AND g.abuse_contact_contract_id=p.contract_id
WHERE p.id=1 AND p.version=1 AND g.abuse_contact_verified=1;
