-- Run ONLY inside an isolated test schema while it exists.
-- Fixture teardown drops each schema. To inspect interactively, pause pytest at
-- a breakpoint after a successful booking, use db.DB_CONFIG['database'], and set
-- @group_id / @trip_id / @room_no from that test. Never select or reset pds here.
SELECT g.GROUP_ID,g.TRIP_ID,g.BOOKED_BY,b.BOOKING_ID,b.ROOM_NO,gu.PASSENGER_ID,
       p.FIRST_NAME,p.LAST_NAME,pu.PACKAGE_ID
FROM XAA_TRAVEL_GROUP g
JOIN XAA_BOOKING b ON b.GROUP_ID=g.GROUP_ID
JOIN XAA_GUEST gu ON gu.BOOKING_ID=b.BOOKING_ID
JOIN XAA_PASSENGER p ON p.PASSENGER_ID=gu.PASSENGER_ID
LEFT JOIN XAA_PURCHASE pu ON pu.BOOKING_ID=gu.BOOKING_ID AND pu.PASSENGER_ID=gu.PASSENGER_ID
WHERE g.GROUP_ID=@group_id
ORDER BY b.ROOM_NO,gu.PASSENGER_ID,pu.PACKAGE_ID;

SELECT g.TRIP_ID,b.ROOM_NO,COUNT(*) AS bookings
FROM XAA_BOOKING b JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID=b.GROUP_ID
WHERE g.TRIP_ID=@trip_id AND b.ROOM_NO=@room_no
GROUP BY g.TRIP_ID,b.ROOM_NO;

SELECT 'groups' AS table_name,COUNT(*) AS records FROM XAA_TRAVEL_GROUP
UNION ALL SELECT 'bookings',COUNT(*) FROM XAA_BOOKING
UNION ALL SELECT 'passengers',COUNT(*) FROM XAA_PASSENGER
UNION ALL SELECT 'guests',COUNT(*) FROM XAA_GUEST
UNION ALL SELECT 'purchases',COUNT(*) FROM XAA_PURCHASE
UNION ALL SELECT 'payments',COUNT(*) FROM XAA_PAYMENT;
