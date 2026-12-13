CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, login TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('student','admin'))
);
CREATE TABLE IF NOT EXISTS logins(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_users(
  telegram_id INTEGER PRIMARY KEY, user_id INTEGER UNIQUE NOT NULL REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS profiles(
  id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id), name TEXT NOT NULL,
  group_name TEXT NOT NULL, skills TEXT NOT NULL, role TEXT NOT NULL, direction TEXT NOT NULL,
  photo TEXT NOT NULL, contact TEXT NOT NULL, visible INTEGER NOT NULL, dating INTEGER NOT NULL,
  legacy TEXT, UNIQUE(owner, legacy)
);
CREATE TABLE IF NOT EXISTS enrollments(
  user_id INTEGER NOT NULL REFERENCES users(id), course TEXT NOT NULL, PRIMARY KEY(user_id,course)
);
CREATE TABLE IF NOT EXISTS plans(
  user_id INTEGER NOT NULL REFERENCES users(id), event TEXT NOT NULL, PRIMARY KEY(user_id,event)
);
CREATE TABLE IF NOT EXISTS catalog_activities(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('course','event')),
  title TEXT NOT NULL, description TEXT NOT NULL, room TEXT NOT NULL,
  schedule TEXT NOT NULL, starts INTEGER
);
CREATE TABLE IF NOT EXISTS lessons(
  id INTEGER PRIMARY KEY, course TEXT NOT NULL, title TEXT NOT NULL, starts INTEGER NOT NULL,
  checkin_open INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS visits(
  user_id INTEGER NOT NULL REFERENCES users(id), lesson INTEGER NOT NULL REFERENCES lessons(id),
  method TEXT NOT NULL, at INTEGER NOT NULL, PRIMARY KEY(user_id,lesson)
);
CREATE TABLE IF NOT EXISTS hidden_visits(
  user_id INTEGER NOT NULL, lesson INTEGER NOT NULL, PRIMARY KEY(user_id,lesson),
  FOREIGN KEY(user_id,lesson) REFERENCES visits(user_id,lesson) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, course TEXT NOT NULL, title TEXT NOT NULL, instructions TEXT NOT NULL,
  due INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions(
  task INTEGER NOT NULL REFERENCES tasks(id), user_id INTEGER NOT NULL REFERENCES users(id),
  answer TEXT NOT NULL, status TEXT NOT NULL, feedback TEXT NOT NULL DEFAULT '',
  submitted INTEGER NOT NULL, PRIMARY KEY(task,user_id)
);
CREATE TABLE IF NOT EXISTS goals(
  course TEXT PRIMARY KEY, visits INTEGER NOT NULL, tasks INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS teams(
  id INTEGER PRIMARY KEY, event TEXT NOT NULL, owner INTEGER NOT NULL REFERENCES users(id),
  title TEXT NOT NULL, looking_for TEXT NOT NULL, UNIQUE(event,owner)
);
CREATE TABLE IF NOT EXISTS team_members(
  team INTEGER NOT NULL REFERENCES teams(id), user_id INTEGER NOT NULL REFERENCES users(id),
  PRIMARY KEY(team,user_id)
);
CREATE TABLE IF NOT EXISTS requests(
  id INTEGER PRIMARY KEY, sender INTEGER NOT NULL REFERENCES users(id),
  receiver INTEGER NOT NULL REFERENCES users(id), sender_profile INTEGER NOT NULL REFERENCES profiles(id),
  receiver_profile INTEGER NOT NULL REFERENCES profiles(id), mode TEXT NOT NULL,
  team INTEGER REFERENCES teams(id), status TEXT NOT NULL DEFAULT 'pending'
);
CREATE UNIQUE INDEX IF NOT EXISTS request_once
ON requests(sender,receiver,mode,COALESCE(team,0)) WHERE status IN ('pending','accepted');
CREATE TABLE IF NOT EXISTS hidden_requests(
  user_id INTEGER NOT NULL REFERENCES users(id), request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
  PRIMARY KEY(user_id,request_id)
);
