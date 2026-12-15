-- Heardle schema. Loaded by Postgres on first start (/docker-entrypoint-initdb.d/).
-- Contract: `songs` mirrors heardle.models.Song. Do not change without notice in the PR.
-- No audio is ever stored here: preview_url is only a link.

CREATE TABLE IF NOT EXISTS public.songs (
    track_id       BIGINT PRIMARY KEY,
    track_name     TEXT        NOT NULL,
    artist_name    TEXT        NOT NULL,
    answer_title   TEXT        NOT NULL,
    aliases        TEXT[]      NOT NULL DEFAULT '{}',
    artwork_url    TEXT        NOT NULL,
    track_view_url TEXT        NOT NULL,
    genre          TEXT        NOT NULL,
    release_date   DATE        NOT NULL,
    explicit       BOOLEAN     NOT NULL,
    preview_url    TEXT        NOT NULL,
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Added after the first deployment: running this file again updates older databases.
ALTER TABLE public.songs ADD COLUMN IF NOT EXISTS credit  TEXT NOT NULL DEFAULT '';
ALTER TABLE public.songs ADD COLUMN IF NOT EXISTS license TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS public.decks (
    id         SERIAL PRIMARY KEY,
    name       TEXT        NOT NULL UNIQUE,
    source     TEXT        NOT NULL,
    frozen     BOOLEAN     NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.deck_songs (
    deck_id  INTEGER NOT NULL REFERENCES public.decks(id) ON DELETE CASCADE,
    track_id BIGINT  NOT NULL REFERENCES public.songs(track_id),
    position INTEGER NOT NULL,
    PRIMARY KEY (deck_id, track_id),
    UNIQUE (deck_id, position)
);

CREATE TABLE IF NOT EXISTS public.games (
    id         SERIAL PRIMARY KEY,
    room_code  TEXT        NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.guesses (
    id         SERIAL PRIMARY KEY,
    game_id    INTEGER  NOT NULL REFERENCES public.games(id) ON DELETE CASCADE,
    round      SMALLINT NOT NULL,
    player     TEXT     NOT NULL,
    text       TEXT     NOT NULL,
    correct    BOOLEAN  NOT NULL,
    elapsed_ms INTEGER  NOT NULL,
    points     INTEGER  NOT NULL DEFAULT 0
);

-- Database-level frozen deck protection:
-- 1. Once public.decks.frozen is TRUE, ordinary SQL cannot unfreeze, modify, or delete the deck
--    (which would otherwise bypass deck_songs protection via ON DELETE CASCADE).
--    Idempotent updates that leave the frozen row unchanged remain allowed.
-- 2. Any INSERT, UPDATE, or DELETE on public.deck_songs locks the referenced parent deck(s)
--    FOR UPDATE in canonical ascending deck_id order (preventing AB-BA deadlocks on
--    cross-deck moves and serializing with concurrent freeze operations) and rejects
--    modifications when any involved deck is frozen.
-- 3. Trigger functions pin search_path = pg_catalog, pg_temp and schema-qualify all objects
--    so caller search_path or pg_temp shadow tables cannot bypass enforcement.
-- 4. Shared `public.songs` rows remain mutable so metadata/preview_url refreshes continue working.

CREATE OR REPLACE FUNCTION public.prevent_frozen_deck_modification()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.frozen THEN
            RAISE EXCEPTION 'deck % is frozen and cannot be deleted', OLD.id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.frozen AND NEW IS DISTINCT FROM OLD THEN
            RAISE EXCEPTION 'deck % is frozen and cannot be modified', OLD.id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_frozen_deck_modification ON public.decks;
CREATE TRIGGER trg_prevent_frozen_deck_modification
BEFORE UPDATE OR DELETE ON public.decks
FOR EACH ROW
EXECUTE FUNCTION public.prevent_frozen_deck_modification();

CREATE OR REPLACE FUNCTION public.prevent_frozen_deck_songs_modification()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_frozen BOOLEAN;
    v_first_id INTEGER;
    v_second_id INTEGER;
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT frozen INTO v_frozen
        FROM public.decks
        WHERE id = NEW.deck_id
        FOR UPDATE;

        IF FOUND AND v_frozen THEN
            RAISE EXCEPTION 'deck % is frozen and cannot be modified', NEW.deck_id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        SELECT frozen INTO v_frozen
        FROM public.decks
        WHERE id = OLD.deck_id
        FOR UPDATE;

        IF FOUND AND v_frozen THEN
            RAISE EXCEPTION 'deck % is frozen and cannot be modified', OLD.deck_id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    ELSIF TG_OP = 'UPDATE' THEN
        v_first_id := LEAST(OLD.deck_id, NEW.deck_id);
        v_second_id := GREATEST(OLD.deck_id, NEW.deck_id);

        SELECT frozen INTO v_frozen
        FROM public.decks
        WHERE id = v_first_id
        FOR UPDATE;

        IF FOUND AND v_frozen THEN
            RAISE EXCEPTION 'deck % is frozen and cannot be modified', v_first_id
                USING ERRCODE = 'check_violation';
        END IF;

        IF v_second_id <> v_first_id THEN
            SELECT frozen INTO v_frozen
            FROM public.decks
            WHERE id = v_second_id
            FOR UPDATE;

            IF FOUND AND v_frozen THEN
                RAISE EXCEPTION 'deck % is frozen and cannot be modified', v_second_id
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END IF;

    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_frozen_deck_songs_modification ON public.deck_songs;
CREATE TRIGGER trg_prevent_frozen_deck_songs_modification
BEFORE INSERT OR UPDATE OR DELETE ON public.deck_songs
FOR EACH ROW
EXECUTE FUNCTION public.prevent_frozen_deck_songs_modification();
