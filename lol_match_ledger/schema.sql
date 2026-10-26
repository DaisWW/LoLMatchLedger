CREATE TABLE IF NOT EXISTS players (
    id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    key TEXT PRIMARY KEY, account TEXT NOT NULL,
    player_id TEXT NOT NULL REFERENCES players(id),
    is_game_id INTEGER NOT NULL DEFAULT 0 CHECK(is_game_id IN (0, 1))
);
CREATE TABLE IF NOT EXISTS series (
    id TEXT PRIMARY KEY, played_on TEXT NOT NULL,
    best_of INTEGER NOT NULL, team_a TEXT NOT NULL, team_b TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    series_id TEXT NOT NULL REFERENCES series(id), number INTEGER NOT NULL,
    winner TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(series_id, number)
);
CREATE TABLE IF NOT EXISTS performances (
    series_id TEXT NOT NULL, game_number INTEGER NOT NULL,
    player_id TEXT NOT NULL REFERENCES players(id), account TEXT NOT NULL,
    team TEXT NOT NULL, champion TEXT NOT NULL,
    kills INTEGER NOT NULL, deaths INTEGER NOT NULL, assists INTEGER NOT NULL,
    rating REAL, mvp INTEGER CHECK(mvp IN (0, 1)),
    position TEXT CHECK(position IN ('上单', '打野', '中单', '下路', '辅助')),
    PRIMARY KEY(series_id, game_number, player_id),
    FOREIGN KEY(series_id, game_number) REFERENCES games(series_id, number)
        ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS game_screenshots (
    series_id TEXT NOT NULL, game_number INTEGER NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(series_id, game_number),
    FOREIGN KEY(series_id, game_number) REFERENCES games(series_id, number)
        ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS rewards (
    series_id TEXT NOT NULL REFERENCES series(id),
    player_id TEXT NOT NULL REFERENCES players(id),
    amount_cents INTEGER NOT NULL, paid_cents INTEGER NOT NULL,
    PRIMARY KEY(series_id, player_id)
);
