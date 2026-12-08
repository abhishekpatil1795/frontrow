SELECT os.event_id, os.seat_id, count(*) AS confirmed_bookings
FROM order_seats AS os
JOIN orders AS o ON o.id = os.order_id
WHERE o.status = 'CONFIRMED'
GROUP BY os.event_id, os.seat_id
HAVING count(*) > 1;
