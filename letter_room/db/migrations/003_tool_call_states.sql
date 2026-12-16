-- Tool tasks need two more labels:
--   tool_calls.state 'rejected': the service said no for good (out of stock, conflict).
--   steps.step release / cancel_build / cancel_booking: compensations get their own timeline rows.

ALTER TABLE app.tool_calls DROP CONSTRAINT tool_calls_state_check;
ALTER TABLE app.tool_calls ADD CONSTRAINT tool_calls_state_check CHECK (state IN (
    'in_flight', 'ok', 'replayed', 'error', 'timeout', 'rate_limited',
    'lost_response', 'abandoned', 'rejected'));

ALTER TABLE app.steps DROP CONSTRAINT steps_step_check;
ALTER TABLE app.steps ADD CONSTRAINT steps_step_check CHECK (step IN (
    'read', 'decide', 'approval', 'reserve', 'build', 'book',
    'release', 'cancel_build', 'cancel_booking', 'finalize'));
