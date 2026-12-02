-- Additive-only migration for existing kjsce_timetable databases.
-- Safe to run multiple times; does not modify or delete any existing records.

USE kjsce_timetable;

SET @has_room_type := (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'rooms'
      AND COLUMN_NAME = 'room_type'
);

SET @ddl := IF(
    @has_room_type = 0,
    'ALTER TABLE rooms ADD COLUMN room_type VARCHAR(20) NOT NULL DEFAULT ''Room''',
    'SELECT ''rooms.room_type already exists'' AS status'
);

PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
