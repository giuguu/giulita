-- Esquema base previo a migrations/001_improvements.sql, reconstruido desde
-- el historial de app.py. Solo se usa en tests de integración contra una
-- base PostgreSQL desechable; nunca se ejecuta en producción.

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Roles que Supabase crea por defecto y que las migraciones mencionan.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        CREATE ROLE anon NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        CREATE ROLE authenticated NOLOGIN;
    END IF;
END;
$$;

CREATE TABLE owners (
    id BIGSERIAL PRIMARY KEY,
    full_name TEXT NOT NULL DEFAULT '',
    rut TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE departments (
    id BIGSERIAL PRIMARY KEY,
    condo TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    capacity INTEGER NOT NULL DEFAULT 2,
    winter_price BIGINT NOT NULL DEFAULT 0,
    summer_price BIGINT NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    owner_id BIGINT REFERENCES owners(id)
);

CREATE TABLE reservations (
    id BIGSERIAL PRIMARY KEY,
    department_id BIGINT NOT NULL REFERENCES departments(id),
    guest TEXT NOT NULL DEFAULT '',
    guest_name TEXT NOT NULL DEFAULT '',
    phone TEXT DEFAULT '',
    check_in TEXT NOT NULL,
    check_in_time TEXT DEFAULT '15:00',
    check_out TEXT NOT NULL,
    check_out_time TEXT DEFAULT '11:00',
    guests INTEGER NOT NULL DEFAULT 1,
    price_night BIGINT NOT NULL DEFAULT 0,
    nights INTEGER NOT NULL DEFAULT 1,
    total BIGINT NOT NULL DEFAULT 0,
    deposit_percent DOUBLE PRECISION NOT NULL DEFAULT 0,
    deposited BIGINT NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Sin abono',
    notes TEXT NOT NULL DEFAULT '',
    check_in_date DATE,
    check_out_date DATE
);

CREATE TABLE payments (
    id BIGSERIAL PRIMARY KEY,
    reservation_id BIGINT NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
    amount BIGINT NOT NULL DEFAULT 0,
    payment_date TEXT NOT NULL DEFAULT '',
    note TEXT DEFAULT ''
);

CREATE TABLE checklist (
    id BIGSERIAL PRIMARY KEY,
    reservation_id BIGINT NOT NULL UNIQUE REFERENCES reservations(id) ON DELETE CASCADE,
    cleaning INTEGER NOT NULL DEFAULT 0,
    internet INTEGER NOT NULL DEFAULT 0,
    inspected INTEGER NOT NULL DEFAULT 0,
    keys INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE condo_images (
    condo_key TEXT PRIMARY KEY,
    condo_name TEXT NOT NULL DEFAULT '',
    image_data BYTEA NOT NULL,
    image_mime TEXT NOT NULL DEFAULT 'image/jpeg',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE owner_liquidation_settings (
    department_id BIGINT PRIMARY KEY REFERENCES departments(id) ON DELETE CASCADE,
    owner_name TEXT NOT NULL DEFAULT '',
    commission_percent SMALLINT NOT NULL DEFAULT 10
        CHECK (commission_percent IN (10, 12)),
    usual_costs JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE owner_liquidations (
    id BIGSERIAL PRIMARY KEY,
    reservation_id BIGINT NOT NULL UNIQUE
        REFERENCES reservations(id) ON DELETE CASCADE,
    owner_name TEXT NOT NULL DEFAULT '',
    condo_name TEXT NOT NULL DEFAULT '',
    department_name TEXT NOT NULL DEFAULT '',
    guest_name TEXT NOT NULL DEFAULT '',
    check_in TEXT NOT NULL,
    check_out TEXT NOT NULL,
    nights INTEGER NOT NULL DEFAULT 0,
    price_night BIGINT NOT NULL DEFAULT 0,
    gross_total BIGINT NOT NULL DEFAULT 0,
    commission_percent SMALLINT NOT NULL CHECK (commission_percent IN (10, 12)),
    commission_amount BIGINT NOT NULL DEFAULT 0,
    expenses JSONB NOT NULL DEFAULT '[]'::jsonb,
    expenses_total BIGINT NOT NULL DEFAULT 0,
    owner_net BIGINT NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
