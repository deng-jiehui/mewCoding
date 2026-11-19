import os

from gateway.loader import load
from gateway.policy import compile_policy


def decide(request):
    tenant, version = request["tenant"], request["version"]
    operation = request.get("operation", "purchase")
    settings = load(tenant, version)
    compiled = compile_policy(tenant, version, operation, settings)
    return {"pid": os.getpid(), "tenant": tenant, "version": version,
            "operation": operation, "amount": request["amount"],
            "loaded_limit": settings["limit"],
            "effective_limit": compiled["limit"],
            "allowed": request["amount"] <= compiled["limit"]}
