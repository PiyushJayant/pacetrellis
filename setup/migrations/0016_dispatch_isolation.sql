-- Only a separately provisioned Toolbox login may inherit this NOLOGIN group.
-- The group can invoke the bounded SECURITY DEFINER entry point, never its
-- implementation, raw queue, or the assistant's actor-bearing commands.
REVOKE ALL ON FUNCTION public.dispatch_command(text, jsonb)
  FROM PUBLIC, productivity_app, productivity_analytics, productivity_privacy, productivity_cdc;
REVOKE ALL ON FUNCTION public.dispatch_task_command(text, jsonb)
  FROM PUBLIC, productivity_app, productivity_dispatch;
REVOKE ALL ON public.dispatch_jobs, public.task_wakeups FROM productivity_dispatch;
GRANT USAGE ON SCHEMA public TO productivity_dispatch;
GRANT EXECUTE ON FUNCTION public.dispatch_command(text, jsonb) TO productivity_dispatch;
