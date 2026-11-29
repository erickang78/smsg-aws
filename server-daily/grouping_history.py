"""Store a snapshot each time a game's grouping is saved."""
import json


def init_grouping_history(connection):
    connection.executescript("""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS game_grouping_history (
    id INTEGER PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    saved_at TEXT,
    groups_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS game_grouping_history_game ON game_grouping_history(game_id, id);
INSERT INTO game_grouping_history(game_id, groups_json)
SELECT g.game_id, g.groups_json FROM game_groupings g
WHERE NOT EXISTS (SELECT 1 FROM game_grouping_history h WHERE h.game_id=g.game_id);
CREATE TRIGGER IF NOT EXISTS game_grouping_history_insert
AFTER INSERT ON game_groupings BEGIN
    INSERT INTO game_grouping_history(game_id, saved_at, groups_json)
    VALUES (NEW.game_id, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), NEW.groups_json);
END;
CREATE TRIGGER IF NOT EXISTS game_grouping_history_update
AFTER UPDATE OF groups_json ON game_groupings BEGIN
    INSERT INTO game_grouping_history(game_id, saved_at, groups_json)
    VALUES (NEW.game_id, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), NEW.groups_json);
END;
COMMIT;
""")


def list_grouping_history(connection, game_id):
    return [
        {"id": entry_id, "version": version, "saved_at": saved_at,
         "groups": json.loads(groups_json), "is_current": bool(is_current)}
        for version, (entry_id, saved_at, groups_json, is_current) in enumerate(connection.execute(
            """
            SELECT h.id, h.saved_at, h.groups_json,
                h.id=MAX(h.id) OVER () AND h.groups_json=g.groups_json
            FROM game_grouping_history h
            LEFT JOIN game_groupings g ON g.game_id=h.game_id
            WHERE h.game_id=? ORDER BY h.id
            """,
            (game_id,),
        ), 1)
    ][::-1]


def use_grouping_history(connection, game_id, entry_id, *, protect_group_scores=False):
    if not isinstance(game_id, str) or not game_id or type(entry_id) is not int or entry_id < 1:
        raise ValueError("사용할 조편성 이력을 선택해주세요.")
    connection.execute("BEGIN IMMEDIATE")
    game_filter = " AND deleted_at IS NULL" if protect_group_scores else ""
    if not connection.execute("SELECT 1 FROM games WHERE id=?" + game_filter, (game_id,)).fetchone():
        raise ValueError("경기를 찾을 수 없습니다.")
    entry = connection.execute(
        "SELECT groups_json FROM game_grouping_history WHERE game_id=? AND id=?",
        (game_id, entry_id),
    ).fetchone()
    if not entry:
        raise ValueError("조편성 이력을 찾을 수 없습니다.")

    groups = json.loads(entry[0])
    member_ids = [member["id"] for group in groups for member in group]
    participants = {row[0] for row in connection.execute(
        "SELECT member_id FROM game_participants WHERE game_id=?", (game_id,)
    )}
    if len(member_ids) != len(participants) or set(member_ids) != participants:
        raise ValueError("현재 참가자와 이력의 참가자가 달라 이 편성을 사용할 수 없습니다.")
    current = connection.execute("SELECT groups_json FROM game_groupings WHERE game_id=?", (game_id,)).fetchone()
    if current and current[0] == entry[0]:
        return
    if protect_group_scores and connection.execute(
        "SELECT 1 FROM game_group_scores WHERE game_id=? LIMIT 1", (game_id,)
    ).fetchone():
        assignments = [{member["id"] for member in group} for group in groups]
        current_assignments = [
            {member["id"] for member in group} for group in json.loads(current[0])
        ] if current else []
        if assignments != current_assignments:
            raise ValueError("조별 점수가 입력되어 조 배정이 다른 편성으로 바꿀 수 없습니다.")

    connection.execute("""
        INSERT INTO game_groupings(game_id, groups_json, group_count, group_size) VALUES (?,?,?,?)
        ON CONFLICT(game_id) DO UPDATE SET groups_json=excluded.groups_json,
            group_count=excluded.group_count, group_size=excluded.group_size
    """, (game_id, entry[0], len(groups), max(map(len, groups))))
