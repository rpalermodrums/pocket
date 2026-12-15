-- SPDX-License-Identifier: AGPL-3.0-only
PRAGMA application_id=1096110657;
PRAGMA user_version=1;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE layers(name TEXT PRIMARY KEY, description TEXT NOT NULL,
                    max_span INTEGER NOT NULL DEFAULT 0 CHECK(max_span>=0));
CREATE TABLE coverage(layer TEXT NOT NULL REFERENCES layers(name), producer TEXT NOT NULL,
                      start_frame INTEGER NOT NULL CHECK(start_frame>=0), end_frame INTEGER NOT NULL,
                      CHECK(end_frame>start_frame));
CREATE INDEX coverage_time ON coverage(layer,start_frame,end_frame);
CREATE TABLE documents(id INTEGER PRIMARY KEY CHECK(id>0), kind TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE records(id INTEGER PRIMARY KEY CHECK(id>0), layer TEXT NOT NULL REFERENCES layers(name),
                     producer TEXT NOT NULL, basis TEXT NOT NULL
                     CHECK(basis IN ('measurement','hypothesis','authored','listener')),
                     start_frame INTEGER NOT NULL CHECK(start_frame>=0), end_frame INTEGER NOT NULL,
                     value TEXT NOT NULL, CHECK(end_frame>start_frame));
CREATE INDEX records_time ON records(layer,start_frame,id);
