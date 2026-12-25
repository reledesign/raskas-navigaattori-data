CREATE TABLE IF NOT EXISTS votes (
  item_id TEXT NOT NULL,
  install_hash TEXT NOT NULL,
  vote TEXT NOT NULL CHECK (vote IN ('yes', 'no')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (item_id, install_hash)
);

CREATE INDEX IF NOT EXISTS idx_votes_item_updated_at
  ON votes (item_id, updated_at);

CREATE TABLE IF NOT EXISTS rate_limits (
  install_hash TEXT NOT NULL,
  window_start INTEGER NOT NULL,
  count INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (install_hash, window_start)
);
