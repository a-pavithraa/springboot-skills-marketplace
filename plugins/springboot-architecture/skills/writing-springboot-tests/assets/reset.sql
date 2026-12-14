-- Runs before each @IntegrationTest class and after each of its tests (see integration-test-annotation.java), in its
-- own transaction, so each test starts from the same state whatever the test before it committed. Postgres; list the tables your migrations
-- create. Leave out the migration history (flyway_schema_history, databasechangelog), the event publication table,
-- and tables a migration fills with reference data that no test changes. Then load each test's own rows with
-- @Sql on the test class.
DO $$
BEGIN
    IF current_database() <> 'test' THEN
        RAISE EXCEPTION 'reset.sql runs only on the test database, not %', current_database();
    END IF;
END $$;

TRUNCATE TABLE {{TABLES}} RESTART IDENTITY CASCADE;
