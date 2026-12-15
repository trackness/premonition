import { useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { healthzOptions } from "@/client/@tanstack/react-query.gen";
import { projectName } from "@/project";

export const Route = createFileRoute("/")({ component: HomePage });

const STATUS = {
  pending: "Connecting to API…",
  success: "API connected",
  error: "Couldn’t reach the API",
} as const;

function HomePage() {
  const { status } = useQuery(healthzOptions());
  return (
    <>
      <h1>{projectName}</h1>
      <p role="status">{STATUS[status]}</p>
    </>
  );
}
