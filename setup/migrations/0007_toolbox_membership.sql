-- Reuse the active membership check from 0003. The application can check
-- one tenant/subject pair without reading subjects or external identity data.
GRANT EXECUTE ON FUNCTION public.tenant_actor_role(UUID, UUID) TO productivity_app;
