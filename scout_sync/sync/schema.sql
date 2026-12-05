-- Scout Sync database schema, created in an empty database with
--     python -m scout_sync.sync --init-database
-- The schema_version setting has to match DatabaseHandler.SCHEMA_VERSION.
-- Statements are separated by semicolons, which must not appear anywhere else.

CREATE TABLE settings (
    name VARCHAR(64) NOT NULL PRIMARY KEY,
    value TEXT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE scouters (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    email VARCHAR(255) NULL COMMENT 'lower case, NULL: no invitations are sent',
    active BOOLEAN NOT NULL DEFAULT TRUE COMMENT 'inactive scouters are not offered for new assignments',
    UNIQUE KEY scouter_name (name),
    UNIQUE KEY scouter_email (email),
    CONSTRAINT scouter_email_lower_case CHECK (email = LOWER(email))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE teams (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    team_permanent_id INT NULL COMMENT 'DBB teamPermanentId, NULL: the team is not scanned for leagues',
    verband_ids JSON NOT NULL DEFAULT '[]' COMMENT 'league list request parameter verbandIds',
    ligatyp_ids JSON NOT NULL DEFAULT '[]' COMMENT 'league list request parameter ligatypIds',
    akg_geschlecht_ids JSON NOT NULL DEFAULT '[]' COMMENT 'league list request parameter akgGeschlechtIds',
    altersklasse_ids JSON NOT NULL DEFAULT '[]' COMMENT 'league list request parameter altersklasseIds',
    spielklasse_ids JSON NOT NULL DEFAULT '[]' COMMENT 'league list request parameter spielklasseIds',
    default_required_scouters TINYINT UNSIGNED NULL COMMENT 'required_scouters of leagues found by the scan',
    UNIQUE KEY team_name (name),
    UNIQUE KEY team_permanent_id (team_permanent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE schedule_leagues (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(255) NOT NULL COMMENT 'league name of the events',
    league_id INT NOT NULL COMMENT 'DBB ligaId',
    team_id INT UNSIGNED NOT NULL COMMENT 'team whose home games are synchronised',
    team_season_id INT NULL COMMENT 'DBB seasonTeamId, matched in addition to the team_permanent_id',
    required_scouters TINYINT UNSIGNED NULL,
    UNIQUE KEY league_team (league_id, team_id),
    CONSTRAINT schedule_leagues_team FOREIGN KEY (team_id) REFERENCES teams (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE arenas (
    id INT NOT NULL PRIMARY KEY COMMENT 'DBB spielfeld id',
    name VARCHAR(255) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE events (
    id VARCHAR(255) NOT NULL PRIMARY KEY,
    datetime DATETIME NULL COMMENT 'UTC',
    location TEXT NULL,
    league TEXT NULL,
    opponent TEXT NULL,
    match_id VARCHAR(64) NULL COMMENT 'DBB matchId, NULL for manual events',
    league_id VARCHAR(64) NULL COMMENT 'DBB ligaId, NULL for manual events',
    schedule_league_id INT UNSIGNED NULL COMMENT 'schedule league the event was downloaded for',
    required_scouters TINYINT UNSIGNED NULL COMMENT 'for manual events',
    CONSTRAINT events_schedule_league FOREIGN KEY (schedule_league_id)
        REFERENCES schedule_leagues (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE event_scouters (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    event_id VARCHAR(255) NOT NULL,
    scouter_id INT UNSIGNED NOT NULL,
    invited BOOLEAN NOT NULL DEFAULT FALSE COMMENT 'the calendar holds an active invitation',
    UNIQUE KEY event_scouter (event_id, scouter_id),
    CONSTRAINT event_scouters_event FOREIGN KEY (event_id)
        REFERENCES events (id) ON DELETE CASCADE,
    CONSTRAINT event_scouters_scouter FOREIGN KEY (scouter_id) REFERENCES scouters (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

INSERT INTO settings (name, value) VALUES
    ('schema_version', '1'),
    ('title', 'Scouting'),
    ('scan_token', '0');
