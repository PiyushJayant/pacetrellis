-- Only a separately provisioned Toolbox login may inherit this NOLOGIN group.
-- The group can invoke the bounded SECURITY DEFINER entry point, never its
-- implementation, raw queue, or the assistant's actor-bearing commands.
REVOKE ALL ON FUNCTION public.dispatch_command(text, jsonb)
  FROM PUBLIC, pacetrellis_app, pacetrellis_analytics, pacetrellis_privacy, pacetrellis_cdc;
REVOKE ALL ON FUNCTION public.dispatch_task_command(text, jsonb)
  FROM PUBLIC, pacetrellis_app, pacetrellis_dispatch;
REVOKE ALL ON public.dispatch_jobs, public.task_wakeups FROM pacetrellis_dispatch;
GRANT USAGE ON SCHEMA public TO pacetrellis_dispatch;
GRANT EXECUTE ON FUNCTION public.dispatch_command(text, jsonb) TO pacetrellis_dispatch;
