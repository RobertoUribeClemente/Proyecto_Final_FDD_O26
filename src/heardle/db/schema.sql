-- Heardle schema. Loaded by Postgres on first start (/docker-entrypoint-initdb.d/).
-- Contract: `songs` mirrors heardle.models.Song. Do not change without notice in the PR.
-- No audio is ever stored here: preview_url is only a link.

CREATE TABLE IF NOT EXISTS songs (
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

CREATE TABLE IF NOT EXISTS decks (
    id         SERIAL PRIMARY KEY,
    name       TEXT        NOT NULL UNIQUE,
    source     TEXT        NOT NULL,
    frozen     BOOLEAN     NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS deck_songs (
    deck_id  INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    track_id BIGINT  NOT NULL REFERENCES songs(track_id),
    position INTEGER NOT NULL,
    PRIMARY KEY (deck_id, track_id),
    UNIQUE (deck_id, position)
);

CREATE TABLE IF NOT EXISTS games (
    id         SERIAL PRIMARY KEY,
    room_code  TEXT        NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS guesses (
    id         SERIAL PRIMARY KEY,
    game_id    INTEGER  NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    round      SMALLINT NOT NULL,
    player     TEXT     NOT NULL,
    text       TEXT     NOT NULL,
    correct    BOOLEAN  NOT NULL,
    elapsed_ms INTEGER  NOT NULL,
    points     INTEGER  NOT NULL DEFAULT 0
);
