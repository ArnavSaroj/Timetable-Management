"""Shared helpers for department-wise reports, CSV exports, and free-slot search."""

import csv
import io
import re

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
DAY_PREFIX = {
    "Monday": "A",
    "Tuesday": "B",
    "Wednesday": "C",
    "Thursday": "D",
    "Friday": "E",
}
TIME_SLOTS = [
    "7:00-8:00",
    "8:00-9:00",
    "9:00-10:00",
    "10:00-11:00",
    "11:00-12:00",
    "12:00-1:00",
    "1:00-2:00",
    "2:00-3:00",
    "3:00-4:00",
    "4:00-5:00",
    "5:00-6:00",
    "6:00-7:00",
]
ACTIVE_TIME_SLOTS = [t for t in TIME_SLOTS if t != "1:00-2:00"]
LUNCH_SLOT = "1:00-2:00"


def ensure_schema_migrated(cursor, conn):
    """Idempotently add rooms.room_type on existing databases without modifying existing rows."""
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'rooms'
          AND COLUMN_NAME = 'room_type'
        """
    )
    has_col = cursor.fetchone()[0] > 0
    if not has_col:
        cursor.execute(
            "ALTER TABLE rooms ADD COLUMN room_type VARCHAR(20) NOT NULL DEFAULT 'Room'"
        )
        conn.commit()
    return True


def _tokenize_shared_depts(shared_str):
    """Split a shared-department string into uppercase tokens."""
    if not shared_str:
        return set()
    return {tok for tok in re.split(r"[,/;\s]+", shared_str.strip().upper()) if tok}


def _dept_matches(primary_dep, shared_dep, target_dept):
    """Return True if target_dept is ALL/empty or matches primary or shared department."""
    if not target_dept or target_dept.upper() == "ALL":
        return True
    target = target_dept.strip().upper()
    if (primary_dep or "").strip().upper() == target:
        return True
    return target in _tokenize_shared_depts(shared_dep)


def _split_faculty_tokens(faculty_str):
    """Split combined faculty strings such as 'VKS/ANP' into individual initials."""
    if not faculty_str:
        return []
    return [tok.strip() for tok in re.split(r"[,/]+", faculty_str) if tok.strip()]


def get_departments(cursor):
    """Return sorted department usernames from users (plus any in faculty/rooms)."""
    depts = set()
    cursor.execute("SELECT username FROM users")
    for (uname,) in cursor.fetchall():
        if uname:
            depts.add(uname.strip().upper())
    cursor.execute("SELECT DISTINCT facdep FROM faculty WHERE facdep IS NOT NULL AND facdep <> ''")
    for (dep,) in cursor.fetchall():
        depts.add(dep.strip().upper())
    cursor.execute("SELECT DISTINCT roomdep FROM rooms WHERE roomdep IS NOT NULL AND roomdep <> ''")
    for (dep,) in cursor.fetchall():
        depts.add(dep.strip().upper())
    return sorted(depts)


def get_all_semesters(cursor):
    """Return list of (year_sem, year, sem) tuples ordered newest first."""
    cursor.execute("SELECT year_sem, year, sem FROM all_timetables ORDER BY id DESC")
    return cursor.fetchall()


def resolve_semester(cursor, requested_sem=None, session_sem=None):
    """Resolve and validate the target timetable table name against all_timetables."""
    semesters = get_all_semesters(cursor)
    valid_names = {row[0] for row in semesters}
    if requested_sem and requested_sem in valid_names:
        return requested_sem, semesters
    if session_sem and session_sem in valid_names:
        return session_sem, semesters
    if semesters:
        return semesters[0][0], semesters
    return None, semesters


def get_busy_map(cursor, year_sem):
    """Return (busy_faculty, busy_rooms) dicts keyed by (day, time)."""
    busy_faculty = {}
    busy_rooms = {}
    if not year_sem:
        return busy_faculty, busy_rooms
    cursor.execute(f"SELECT day, time, faculty, room FROM `{year_sem}`")
    for day, time_val, faculty_val, room_val in cursor.fetchall():
        key = (day, time_val)
        fac_set = busy_faculty.setdefault(key, set())
        for fac in _split_faculty_tokens(faculty_val):
            fac_set.add(fac.upper())
        if room_val:
            busy_rooms.setdefault(key, set()).add(room_val.strip().upper())
    return busy_faculty, busy_rooms


def _fetch_filtered_resources(cursor, resource_kind, department="ALL"):
    """Fetch matching resources as (code, display_label, primary_dep, shared_dep, kind_label)."""
    resources = []
    if resource_kind == "faculty":
        cursor.execute("SELECT facinit, facname, facdep, facshdep FROM faculty ORDER BY facinit ASC")
        for facinit, facname, facdep, facshdep in cursor.fetchall():
            if _dept_matches(facdep, facshdep, department):
                resources.append((facinit, facname, facdep, facshdep or "", "Faculty"))
    elif resource_kind in ("room", "lab"):
        target_type = "Lab" if resource_kind == "lab" else "Room"
        cursor.execute(
            "SELECT roomno, roomdes, roomdep, roomshdep, room_type FROM rooms ORDER BY roomno ASC"
        )
        for roomno, roomdes, roomdep, roomshdep, room_type in cursor.fetchall():
            effective_type = (room_type or "").strip() or "Room"
            if effective_type.lower() == target_type.lower() and _dept_matches(roomdep, roomshdep, department):
                resources.append((roomno, roomdes, roomdep, roomshdep or "", effective_type))
    return resources


def build_free_grid(cursor, year_sem, resource_kind, department="ALL"):
    """Build HTML timetable table string and CSV rows for free faculty, rooms, or labs."""
    resources = _fetch_filtered_resources(cursor, resource_kind, department)
    busy_faculty, busy_rooms = get_busy_map(cursor, year_sem)
    busy_lookup = busy_faculty if resource_kind == "faculty" else busy_rooms

    table_head = "<thead><tr><th>Time/Day</th>" + "".join(f"<th>{d}</th>" for d in DAYS) + "</tr></thead>"
    table_body = "<tbody>"
    csv_headers = ["Time/Day"] + DAYS
    csv_rows = []

    for time_val in TIME_SLOTS:
        if time_val == LUNCH_SLOT:
            table_body += (
                f"<tr><td class='timeslot' style='text-align: center;'>{time_val}</td>"
                '<td colspan=5 style="text-align: center;" class="lunch">LUNCH BREAK</td></tr>'
            )
            csv_rows.append([time_val] + ["LUNCH BREAK"] * len(DAYS))
            continue

        row_html = f"<tr><td class='timeslot' style='text-align: center;'>{time_val}</td>"
        csv_row = [time_val]
        for day in DAYS:
            busy_set = busy_lookup.get((day, time_val), set())
            free_codes = [code for code, *_ in resources if code.strip().upper() not in busy_set]
            cell_text = ", ".join(free_codes)
            row_html += f"<td colspan=1>{cell_text}</td>"
            csv_row.append(cell_text)
        row_html += "</tr>"
        table_body += row_html
        csv_rows.append(csv_row)

    table_body += "</tbody>"
    return table_head + table_body, csv_headers, csv_rows


def _build_subject_lookup(cursor):
    """Map (subabb_upper, subclass_upper) and subabb_upper to full subject name."""
    exact_map = {}
    fallback_map = {}
    cursor.execute("SELECT subabb, subclass, subname FROM subjects")
    for subabb, subclass, subname in cursor.fetchall():
        abb_key = (subabb or "").strip().upper()
        cls_key = (subclass or "").strip().upper()
        if abb_key:
            exact_map[(abb_key, cls_key)] = subname
            fallback_map.setdefault(abb_key, subname)
    return exact_map, fallback_map


def _parse_year_from_class(class_name):
    """Extract academic year token (e.g. SY, TY, LY, FY) from class string."""
    parts = (class_name or "").strip().split()
    return parts[0] if parts else ""


def get_faculty_load_data(cursor, year_sem, department="ALL"):
    """Compute department-filtered faculty summary load and detailed allocation rows."""
    faculty_list = _fetch_filtered_resources(cursor, "faculty", department)
    fac_by_upper = {code.strip().upper(): (code, name, dep) for code, name, dep, *_ in faculty_list}

    exact_sub_map, fallback_sub_map = _build_subject_lookup(cursor)

    summary_map = {
        code: {
            "facinit": code,
            "facname": name,
            "department": dep,
            "subjects": {},
            "total": 0,
        }
        for code, name, dep, *_ in faculty_list
    }
    detailed_slots = {}

    if year_sem:
        cursor.execute(
            f"SELECT class, subject, slot, day, time, faculty, room, batch, type, division FROM `{year_sem}`"
        )
        seen_summary_keys = set()
        for class_name, subject, slot, day, time_val, faculty_val, room, batch, slot_type, division in cursor.fetchall():
            for fac_token in _split_faculty_tokens(faculty_val):
                fac_entry = fac_by_upper.get(fac_token.upper())
                if not fac_entry:
                    continue
                facinit = fac_entry[0]

                unique_summary_key = (facinit, subject, slot, day, time_val, room, slot_type)
                if unique_summary_key not in seen_summary_keys:
                    seen_summary_keys.add(unique_summary_key)
                    sub_dict = summary_map[facinit]["subjects"].setdefault(
                        subject, {"L": 0, "T": 0, "P": 0}
                    )
                    upper_type = (slot_type or "").upper()
                    if "L" in upper_type:
                        sub_dict["L"] += 1
                    elif "T" in upper_type:
                        sub_dict["T"] += 1
                    else:
                        sub_dict["P"] += 1
                    summary_map[facinit]["total"] += 1

                course_name = exact_sub_map.get(
                    ((subject or "").strip().upper(), (class_name or "").strip().upper()),
                    fallback_sub_map.get((subject or "").strip().upper(), subject),
                )
                year_val = _parse_year_from_class(class_name)
                detail_key = (facinit, course_name, year_val, division, batch, slot_type)
                detailed_slots.setdefault(detail_key, set()).add((slot, day, time_val))

    summary_rows = list(summary_map.values())
    detailed_rows = []
    for idx, (detail_key, slot_set) in enumerate(sorted(detailed_slots.items()), start=1):
        facinit, course_name, year_val, division, batch, slot_type = detail_key
        detailed_rows.append(
            {
                "sr_no": idx,
                "facinit": facinit,
                "course_name": course_name,
                "year": year_val,
                "division": division,
                "batch": batch,
                "type": slot_type,
                "hours": len(slot_set),
            }
        )
    return summary_rows, detailed_rows


def build_faculty_load_table_html(summary_rows):
    """Render HTML table string matching all_faculty_info.html styling."""
    table_head = (
        "<thead><tr>"
        "<th>Faculty Initials</th><th>Faculty Name</th><th>Department</th>"
        "<th>Faculty Load (L / T / P)</th><th>Total Load</th>"
        "</tr></thead>"
    )
    table_body = "<tbody>"
    for row in summary_rows:
        load_parts = []
        for sub, counts in sorted(row["subjects"].items()):
            sub_total = counts["L"] + counts["T"] + counts["P"]
            load_parts.append(
                f"{sub}: {sub_total} (L:{counts['L']}, T:{counts['T']}, P:{counts['P']})"
            )
        load_html = "<br>".join(load_parts) if load_parts else "0"
        table_body += (
            f"<tr><td>{row['facinit']}</td><td>{row['facname']}</td>"
            f"<td>{row['department']}</td><td>{load_html}</td>"
            f"<td>{row['total']}</td></tr>"
        )
    table_body += "</tbody>"
    return table_head + table_body


def search_free_slots(
    cursor,
    year_sem,
    department="ALL",
    resource_type="ALL",
    day="ALL",
    time_slot="ALL",
    consecutive_hours=1,
    query_text="",
):
    """Search free faculty, rooms, and/or labs across department or college."""
    try:
        duration = max(1, min(int(consecutive_hours or 1), 4))
    except (TypeError, ValueError):
        duration = 1

    kinds = ["faculty", "room", "lab"] if resource_type == "ALL" else [resource_type]
    target_days = DAYS if day == "ALL" else [d for d in DAYS if d == day]
    busy_faculty, busy_rooms = get_busy_map(cursor, year_sem)
    needle = (query_text or "").strip().lower()

    results = []
    for kind in kinds:
        resources = _fetch_filtered_resources(cursor, kind, department)
        busy_lookup = busy_faculty if kind == "faculty" else busy_rooms

        for code, detail, primary_dep, shared_dep, kind_label in resources:
            if needle and needle not in code.lower() and needle not in (detail or "").lower():
                continue
            dept_display = f"{primary_dep} (Shared: {shared_dep})" if shared_dep else primary_dep

            for d in target_days:
                for start_idx in range(len(TIME_SLOTS) - duration + 1):
                    window = TIME_SLOTS[start_idx : start_idx + duration]
                    if LUNCH_SLOT in window:
                        continue
                    if time_slot != "ALL" and window[0] != time_slot:
                        continue

                    is_free = all(
                        code.strip().upper() not in busy_lookup.get((d, slot_t), set())
                        for slot_t in window
                    )
                    if is_free:
                        start_t = window[0].split("-")[0]
                        end_t = window[-1].split("-")[1]
                        slot_codes = ", ".join(
                            f"{DAY_PREFIX[d]}{TIME_SLOTS.index(t) + 1}" for t in window
                        )
                        results.append(
                            {
                                "resource": code,
                                "detail": detail,
                                "type": kind_label,
                                "department": dept_display,
                                "day": d,
                                "time_range": f"{start_t}-{end_t}",
                                "slot_codes": slot_codes,
                            }
                        )
    return results


def make_csv_bytes(headers, rows):
    """Serialize headers and row lists into UTF-8 CSV string."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return output.getvalue()
