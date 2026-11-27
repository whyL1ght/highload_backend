-- Fixed set of expired rows used by bench/run_e3.py to restore the table before every cleanup run.
DROP TABLE IF EXISTS public.expired_snap;
CREATE TABLE public.expired_snap AS SELECT * FROM v0.pastes WHERE expires_at < now();
