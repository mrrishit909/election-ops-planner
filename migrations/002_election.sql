-- Domain model. Names follow the blueprint's schema; additions are marked (+). Nothing here records how anyone votes.

CREATE TABLE elections (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants UNIQUE, name text NOT NULL, model_seed int NOT NULL, election_date date NOT NULL, clock_hour numeric NOT NULL, created_at timestamptz NOT NULL DEFAULT now());   -- (+) seed and the clock on the day
SELECT enable_tenant_rls('elections');

CREATE TABLE polling_places (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, name text NOT NULL, geom_x numeric NOT NULL, geom_y numeric NOT NULL, capacity int NOT NULL, accessible boolean NOT NULL, open_time time NOT NULL, close_time time NOT NULL,
  kind text NOT NULL, status text NOT NULL DEFAULT 'open', sim_index int NOT NULL);   -- (+) kind, operational status, index; capacity is booths
SELECT enable_tenant_rls('polling_places');

CREATE TABLE precincts (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, code text NOT NULL, registered_count int NOT NULL, polling_place_id uuid NOT NULL REFERENCES polling_places, UNIQUE (tenant_id, code));
SELECT enable_tenant_rls('precincts');

CREATE TABLE equipment (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, equipment_type text NOT NULL, serial_no text NOT NULL, status text NOT NULL, location_id uuid REFERENCES polling_places, UNIQUE (tenant_id, serial_no));   -- location null = the depot
SELECT enable_tenant_rls('equipment');
CREATE INDEX equipment_location ON equipment (tenant_id, location_id, equipment_type, status);

CREATE TABLE poll_workers (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, worker_token text NOT NULL, skills text[] NOT NULL, assigned_place uuid REFERENCES polling_places, shift_start timestamptz, shift_end timestamptz, role text, UNIQUE (tenant_id, worker_token));   -- (+) role
SELECT enable_tenant_rls('poll_workers');

CREATE TABLE inventory (polling_place_id uuid NOT NULL REFERENCES polling_places, item_type text NOT NULL, qty_planned int NOT NULL, qty_on_hand int NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), tenant_id uuid NOT NULL REFERENCES tenants, PRIMARY KEY (polling_place_id, item_type));
SELECT enable_tenant_rls('inventory');

CREATE TABLE incidents (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, polling_place_id uuid NOT NULL REFERENCES polling_places, reported_at timestamptz NOT NULL, incident_type text NOT NULL, severity int NOT NULL CHECK (severity BETWEEN 1 AND 5), status text NOT NULL DEFAULT 'open', details text,
  reported_by uuid, resolved_at timestamptz);   -- (+)
SELECT enable_tenant_rls('incidents');

CREATE TABLE queue_observations (polling_place_id uuid NOT NULL REFERENCES polling_places, ts timestamptz NOT NULL, queue_len int NOT NULL, estimated_wait_min numeric, tenant_id uuid NOT NULL REFERENCES tenants, source text NOT NULL DEFAULT 'poll worker',   -- (+)
  PRIMARY KEY (polling_place_id, ts));
SELECT enable_tenant_rls('queue_observations');

CREATE TABLE dispatches (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, polling_place_id uuid NOT NULL REFERENCES polling_places, equipment_ids uuid[] NOT NULL DEFAULT '{}', worker_ids uuid[] NOT NULL DEFAULT '{}', requested_at timestamptz NOT NULL DEFAULT now(), eta timestamptz, status text NOT NULL DEFAULT 'en route', incident_id uuid REFERENCES incidents, requested_by uuid);   -- (+)
SELECT enable_tenant_rls('dispatches');

CREATE TABLE plans (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, created_at timestamptz NOT NULL DEFAULT now(), created_by uuid, summary jsonb NOT NULL, items jsonb NOT NULL);   -- (+)
SELECT enable_tenant_rls('plans');
