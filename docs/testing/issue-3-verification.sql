-- Issue #3 verification queries. Run against a disposable test schema while its
-- fixture exists. Do not USE pds or seed/reset a shared database.
-- Substitute the group ID reported by the test run. Fixtures are dropped after
-- each test; docs/testing/issue-3-results.json preserves the executed values.
SET @group_id = 100281;

-- Verify actual dates, room type/location, base rate, and guest birth dates.
-- These are inputs to an independent calculation, not a billing-view oracle.
SELECT t.TRIP_ID, t.START_TIME, t.END_TIME,
       DATEDIFF(DATE(t.END_TIME), DATE(t.START_TIME)) AS sailing_nights,
       b.ROOM_NO, s.TYPE_ID, s.LOCATION, r.PRICE AS rate_per_guest_night,
       p.PASSENGER_ID, p.FIRST_NAME, p.BIRTH_DATE
FROM XAA_TRAVEL_GROUP tg
JOIN XAA_TRIP t ON t.TRIP_ID = tg.TRIP_ID
JOIN XAA_BOOKING b ON b.GROUP_ID = tg.GROUP_ID
JOIN XAA_STATEROOM s ON s.ROOM_NO = b.ROOM_NO
JOIN XAA_RATE r ON r.TRIP_ID = t.TRIP_ID
              AND r.TYPE_ID = s.TYPE_ID AND r.LOCATION = s.LOCATION
JOIN XAA_GUEST gu ON gu.BOOKING_ID = b.BOOKING_ID
JOIN XAA_PASSENGER p ON p.PASSENGER_ID = gu.PASSENGER_ID
WHERE tg.GROUP_ID = @group_id
ORDER BY b.ROOM_NO, p.PASSENGER_ID;

SELECT c.BOOKING_ID, c.PASSENGER_ID, p.FIRST_NAME,
       c.AGE_AT_SAILING, c.NIGHTS, c.NIGHTLY_RATE, c.ROOM_CHARGE
FROM XAA_V_GUEST_CHARGE c
JOIN XAA_PASSENGER p USING (PASSENGER_ID)
WHERE c.GROUP_ID = @group_id
ORDER BY p.FIRST_NAME;

SELECT PACKAGE_ID, BOOKING_ID, PASSENGER_ID, PRICE, PRICE_BASIS,
       NIGHTS, PACKAGE_CHARGE
FROM XAA_V_PURCHASE_CHARGE
WHERE GROUP_ID = @group_id
ORDER BY PACKAGE_ID, PASSENGER_ID;

SELECT GROUP_ID, TRIP_ID, BOOKED_BY, ROOMS, GUESTS,
       ROOM_TOTAL, PACKAGE_TOTAL, BILLED, PAID, BILLED - PAID AS balance_due
FROM XAA_V_GROUP_BALANCE
WHERE GROUP_ID = @group_id;

SELECT pu.*
FROM XAA_PURCHASE pu
JOIN XAA_BOOKING b USING (BOOKING_ID)
WHERE b.GROUP_ID = @group_id
ORDER BY pu.BOOKING_ID, pu.PASSENGER_ID, pu.PACKAGE_ID;

-- Compare these counts before and after a rejected submission.
SELECT 'XAA_TRAVEL_GROUP' AS table_name, COUNT(*) AS row_count FROM XAA_TRAVEL_GROUP
UNION ALL SELECT 'XAA_BOOKING', COUNT(*) FROM XAA_BOOKING
UNION ALL SELECT 'XAA_PASSENGER', COUNT(*) FROM XAA_PASSENGER
UNION ALL SELECT 'XAA_GUEST', COUNT(*) FROM XAA_GUEST
UNION ALL SELECT 'XAA_PURCHASE', COUNT(*) FROM XAA_PURCHASE;
