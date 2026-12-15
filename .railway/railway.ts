import { defineRailway, github, project, service, volume } from "railway/iac";

export default defineRailway((context) => {
  const repository = process.env.PILOT_GITHUB_REPO;
  if (!repository || !/^[\w.-]+\/[\w.-]+$/.test(repository)) {
    throw new Error("Set PILOT_GITHUB_REPO to the GitHub source in owner/repository form.");
  }

  const data = volume("pilot-data", { sizeMB: 512 });
  const app = service("pilot-rag", {
    source: github(repository, { branch: process.env.PILOT_GITHUB_BRANCH || "main" }),
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/health",
    healthcheckTimeout: 45,
    replicas: 1,
    volumeMounts: { "/data": data },
    env: {
      ADMIN_PASSWORD: { generator: "${{secret(48)}}", isSealed: false },
      OPENAI_API_KEY: context.shared.OPENAI_API_KEY,
      RAILWAY_RUN_UID: "0",
    },
  });

  return project(context.projectName || "pilot-rag", { resources: [app, data] });
});
