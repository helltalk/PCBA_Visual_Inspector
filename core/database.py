"""SQLite 检验记录与版本追溯。

第一版就保留：原始图/BOM/坐标 SHA-256、标定参数版本、检验规则版本、
人工复核记录，避免后期投入使用后无法追溯「这块板当时用的是哪套基准」。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT UNIQUE, pcba_name TEXT, archive_id TEXT,
    created_at TEXT, project_json TEXT,
    bom_sha256 TEXT, pnp_sha256 TEXT, golden_sha256 TEXT,
    rules_version TEXT
);
CREATE TABLE IF NOT EXISTS calibrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT, side TEXT, created_at TEXT, params_json TEXT,
    verified INTEGER, rms_px REAL, max_px REAL, points INTEGER,
    note TEXT
);
CREATE TABLE IF NOT EXISTS inspections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT, side TEXT, timestamp TEXT,
    golden_sha256 TEXT, current_path TEXT,
    rules_version TEXT, calibration_note TEXT, calibration_verified INTEGER,
    align_method TEXT, align_score REAL,
    summary_json TEXT, result_json_path TEXT, operator TEXT
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_id INTEGER, designator TEXT, side TEXT, footprint TEXT,
    verdict TEXT, defect_type TEXT,
    dx_mm REAL, dy_mm REAL, dist_mm REAL, dtheta_deg REAL,
    confidence REAL, ncc REAL, reason TEXT, roi TEXT,
    golden_crop TEXT, current_crop TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_id INTEGER, designator TEXT, reviewer TEXT,
    decision TEXT, note TEXT, timestamp TEXT
);
CREATE INDEX IF NOT EXISTS idx_results_insp ON results(inspection_id);
CREATE INDEX IF NOT EXISTS idx_results_des ON results(designator);
"""


class InspectionDB:
    def __init__(self, path=None):
        from .paths import DB_PATH, ensure_user_dirs
        ensure_user_dirs()
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self):
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    # ---- 项目 ----
    def save_project(self, project: dict):
        f = project.get("files", {})
        self.conn.execute("""
            INSERT INTO projects(model,pcba_name,archive_id,created_at,project_json,
                                 bom_sha256,pnp_sha256,golden_sha256,rules_version)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(model) DO UPDATE SET
              pcba_name=excluded.pcba_name, project_json=excluded.project_json,
              bom_sha256=excluded.bom_sha256, pnp_sha256=excluded.pnp_sha256,
              golden_sha256=excluded.golden_sha256, rules_version=excluded.rules_version
        """, (project.get("model", ""), project.get("pcba_name", ""),
              project.get("archive_id", ""), project.get("created_at", ""),
              json.dumps(project, ensure_ascii=False),
              f.get("bom_sha256", ""), f.get("pickplace_sha256", ""),
              f.get("reference_sha256", ""), project.get("rules_version", "")))
        self.conn.commit()

    # ---- 标定 ----
    def save_calibration(self, model, side, cal_dict, note=""):
        ev = cal_dict.get("evaluation", {}) or {}
        cur = self.conn.execute("""
            INSERT INTO calibrations(model,side,created_at,params_json,verified,
                                     rms_px,max_px,points,note)
            VALUES(?,?,?,?,?,?,?,?,?)
        """, (model, side, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              json.dumps(cal_dict, ensure_ascii=False),
              1 if cal_dict.get("verified") else 0,
              ev.get("rms_px"), ev.get("max_px"), ev.get("points", 0), note))
        self.conn.commit()
        return cur.lastrowid

    def calibration_history(self, model, side=None):
        q = "SELECT * FROM calibrations WHERE model=?"
        args = [model]
        if side:
            q += " AND side=?"
            args.append(side)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY id DESC", args)]

    # ---- 检验 ----
    def save_inspection(self, res, operator="OP001", result_json_path=""):
        cur = self.conn.execute("""
            INSERT INTO inspections(model,side,timestamp,golden_sha256,current_path,
                 rules_version,calibration_note,calibration_verified,
                 align_method,align_score,summary_json,result_json_path,operator)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (res.model, res.side, res.timestamp, res.golden_sha256,
              res.current_path, res.rules_version, res.calibration_note,
              1 if res.calibration_verified else 0,
              res.alignment.get("method", ""),
              float(res.alignment.get("score", 0) or 0),
              json.dumps(res.summary, ensure_ascii=False),
              result_json_path, operator))
        iid = cur.lastrowid
        self.conn.executemany("""
            INSERT INTO results(inspection_id,designator,side,footprint,verdict,
                defect_type,dx_mm,dy_mm,dist_mm,dtheta_deg,confidence,ncc,
                reason,roi,golden_crop,current_crop)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, [(iid, i.designator, i.side, i.footprint, i.verdict, i.defect_type,
               i.dx_mm, i.dy_mm, i.dist_mm, i.dtheta_deg, i.confidence, i.ncc,
               i.reason, json.dumps(i.roi), i.golden_crop, i.current_crop)
              for i in res.items])
        self.conn.commit()
        return iid

    def list_inspections(self, model=None, limit=50):
        q = "SELECT * FROM inspections"
        args = []
        if model:
            q += " WHERE model=?"
            args.append(model)
        return [dict(r) for r in self.conn.execute(
            q + " ORDER BY id DESC LIMIT ?", args + [limit])]

    def get_results(self, inspection_id, verdict=None):
        q = "SELECT * FROM results WHERE inspection_id=?"
        args = [inspection_id]
        if verdict:
            q += " AND verdict=?"
            args.append(verdict)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY id", args)]

    # ---- 人工复核 ----
    def add_review(self, inspection_id, designator, reviewer, decision, note=""):
        cur = self.conn.execute("""
            INSERT INTO reviews(inspection_id,designator,reviewer,decision,note,timestamp)
            VALUES(?,?,?,?,?,?)
        """, (inspection_id, designator, reviewer, decision, note,
              datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        self.conn.commit()
        return cur.lastrowid

    def reviews(self, inspection_id):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM reviews WHERE inspection_id=? ORDER BY id", (inspection_id,))]

    def stats(self):
        return {
            "projects": self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
            "calibrations": self.conn.execute("SELECT COUNT(*) FROM calibrations").fetchone()[0],
            "inspections": self.conn.execute("SELECT COUNT(*) FROM inspections").fetchone()[0],
            "results": self.conn.execute("SELECT COUNT(*) FROM results").fetchone()[0],
            "reviews": self.conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0],
        }
