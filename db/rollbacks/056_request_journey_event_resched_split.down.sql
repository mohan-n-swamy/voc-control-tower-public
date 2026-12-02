BEGIN;
ALTER TABLE request_journey.event DROP CONSTRAINT event_event_type_check;
ALTER TABLE request_journey.event ADD CONSTRAINT event_event_type_check
    CHECK (event_type IN (
        'appointment_scheduled', 'appointment_rescheduled', 'appointment_final',
        'task_assigned', 'task_force_assigned',
        'address_requested', 'address_received',
        'task_started', 'task_arrived', 'task_completed',
        'request_created', 'request_completed',
        'slot_rescheduled', 'address_changed',
        'communication_sent', 'report_published'
    ));
DELETE FROM migrations.applied WHERE name = '056_request_journey_event_resched_split';
COMMIT;
