import connectToDatabase from "@/lib/db/mongoose";
import { Resource } from "@/lib/db/models/Resource";
import { getFileFromPostgres } from "@/lib/storage/postgres";
import {
  knowledgeToResourceAiMetadata,
  type ResourceAiMetadata,
} from "@/lib/ai-metadata";

const DEFAULT_AI_URL = "http://127.0.0.1:8000";
const MAX_AI_BYTES = 25 * 1024 * 1024;
const ALLOWED_AI_MIMES = new Set([
  "application/pdf",
  "image/jpeg",
  "image/png",
  "image/webp",
]);

export function getAiBackendUrl(): string {
  return (process.env.HELPJUNIORS_AI_URL || DEFAULT_AI_URL).replace(/\/+$/, "");
}

export async function callAiBackend(
  path: string,
  options: {
    token: string;
    method?: "GET" | "POST";
    body?: BodyInit;
    contentType?: string;
    timeoutMs?: number;
  }
): Promise<Response> {
  const url = `${getAiBackendUrl()}${path}`;
  const headers = new Headers();
  headers.set("Authorization", `Bearer ${options.token}`);

  const internalSecret = process.env.INTERNAL_API_SECRET?.trim();
  if (internalSecret) {
    headers.set("X-Internal-Token", internalSecret);
  }
  if (options.contentType) {
    headers.set("Content-Type", options.contentType);
  }

  return fetch(url, {
    method: options.method || "GET",
    headers,
    body: options.body,
    cache: "no-store",
    signal: AbortSignal.timeout(options.timeoutMs ?? 55000),
  });
}

function inferMimeType(fileName: string, headerMime?: string | null): string {
  const cleaned = (headerMime || "").split(";")[0].trim().toLowerCase();
  if (ALLOWED_AI_MIMES.has(cleaned)) {
    return cleaned;
  }
  const lower = fileName.toLowerCase();
  if (lower.endsWith(".pdf")) return "application/pdf";
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".webp")) return "image/webp";
  return cleaned || "application/octet-stream";
}

export interface ResourceLike {
  _id: string | { toString(): string };
  title: string;
  fileUrl: string;
  fileName: string;
  storageProvider: string;
  status: string;
  aiMetadata?: ResourceAiMetadata | null;
}

export async function loadResourceBinaryForAi(
  resource: ResourceLike
): Promise<{ bytes: Buffer; mimeType: string; fileName: string } | null> {
  if (
    resource.storageProvider === "postgres" ||
    resource.fileUrl.startsWith("/api/files/")
  ) {
    const fileId = resource.fileUrl.split("/api/files/").pop()?.split("?")[0]?.trim();
    if (!fileId) return null;
    const stored = await getFileFromPostgres(fileId);
    if (!stored || !stored.data || stored.data.length === 0) return null;
    if (stored.data.length > MAX_AI_BYTES) return null;
    const mimeType = inferMimeType(stored.fileName || resource.fileName, stored.mimeType);
    if (!ALLOWED_AI_MIMES.has(mimeType)) return null;
    return {
      bytes: Buffer.from(stored.data),
      mimeType,
      fileName: stored.fileName || resource.fileName || "resource.pdf",
    };
  }

  if (resource.fileUrl.startsWith("https://")) {
    const res = await fetch(resource.fileUrl, {
      cache: "no-store",
      signal: AbortSignal.timeout(20000),
    });
    if (!res.ok) return null;
    const arr = await res.arrayBuffer();
    if (arr.byteLength === 0 || arr.byteLength > MAX_AI_BYTES) return null;
    const mimeType = inferMimeType(resource.fileName, res.headers.get("content-type"));
    if (!ALLOWED_AI_MIMES.has(mimeType)) return null;
    return {
      bytes: Buffer.from(arr),
      mimeType,
      fileName: resource.fileName || "resource.pdf",
    };
  }

  return null;
}

async function syncKnowledgeToMongo(
  resourceId: string,
  knowledge: Record<string, any>
): Promise<void> {
  const fromGraph = knowledgeToResourceAiMetadata(knowledge);
  if (!fromGraph) return;

  try {
    await connectToDatabase();
    const doc = await Resource.findById(resourceId).lean();
    if (!doc) return;
    const prev = (doc as any).aiMetadata as ResourceAiMetadata | undefined;

    const merged: ResourceAiMetadata = {
      ...fromGraph,
      summary: prev?.summary || fromGraph.summary,
      subjectCode: prev?.subjectCode || fromGraph.subjectCode,
      language: prev?.language || fromGraph.language,
      examinationType: prev?.examinationType || fromGraph.examinationType,
      pageCount: prev?.pageCount ?? fromGraph.pageCount,
      topics: fromGraph.topics.length > 0 ? fromGraph.topics : prev?.topics || [],
      subtopics: prev?.subtopics || fromGraph.subtopics,
      concepts: fromGraph.concepts.length > 0 ? fromGraph.concepts : prev?.concepts || [],
      definitions:
        fromGraph.definitions.length > 0
          ? fromGraph.definitions
          : prev?.definitions || [],
      equations: prev?.equations || fromGraph.equations,
      questions:
        fromGraph.questions.length > 0 ? fromGraph.questions : prev?.questions || [],
      graphragDocumentId: knowledge.document_id || prev?.graphragDocumentId,
      extractionStatus: "indexed",
      extractedAt: new Date(),
    };

    await Resource.updateOne({ _id: resourceId }, { $set: { aiMetadata: merged } });
  } catch {
    // Non-fatal: GraphRAG index remains valid even if Mongo cache backfill skips.
  }
}

export async function ensureResourceIndexedInAi(options: {
  resource: ResourceLike;
  token: string;
  preloadedBytes?: Buffer;
  preloadedMimeType?: string;
}): Promise<{ indexed: boolean; knowledge?: any; pending?: boolean }> {
  const resourceId = options.resource._id.toString();

  // 1. Check if Milestone 4 already has indexed intelligence
  const existingResp = await callAiBackend(
    `/api/v1/intelligence/documents/by-resource/${encodeURIComponent(resourceId)}`,
    { token: options.token, method: "GET", timeoutMs: 12000 }
  );
  if (existingResp.ok) {
    const knowledge = await existingResp.json();
    await syncKnowledgeToMongo(resourceId, knowledge);
    return { indexed: true, knowledge };
  }
  if (existingResp.status !== 404) {
    return { indexed: false };
  }

  // Only public moderator-approved resources auto-enter the indexing pipeline
  if (options.resource.status !== "approved") {
    return { indexed: false };
  }

  // 2. Load source binary safely server-side (or reuse preloaded upload buffer)
  let loaded: { bytes: Buffer; mimeType: string; fileName: string } | null = null;
  if (
    options.preloadedBytes &&
    options.preloadedBytes.length > 0 &&
    options.preloadedBytes.length <= MAX_AI_BYTES
  ) {
    const mime = inferMimeType(options.resource.fileName, options.preloadedMimeType);
    if (ALLOWED_AI_MIMES.has(mime)) {
      loaded = {
        bytes: options.preloadedBytes,
        mimeType: mime,
        fileName: options.resource.fileName || "resource.pdf",
      };
    }
  } else {
    loaded = await loadResourceBinaryForAi(options.resource);
  }
  if (!loaded) {
    return { indexed: false };
  }

  // 3. Submit to Milestone 3 extraction (returns cached immediately or queues background job)
  const form = new FormData();
  form.append(
    "file",
    new Blob([new Uint8Array(loaded.bytes)], { type: loaded.mimeType }),
    loaded.fileName
  );
  form.append("mongo_resource_id", resourceId);
  form.append("access_scope", "public");
  form.append("moderation_approved", "true");
  form.append("privacy_consent_granted", "true");
  form.append("document_title", options.resource.title.slice(0, 255));
  form.append("storage_provider", options.resource.storageProvider || "postgres");

  const extCreateResp = await callAiBackend("/api/v1/extraction/jobs", {
    token: options.token,
    method: "POST",
    body: form,
    timeoutMs: 30000,
  });
  if (!extCreateResp.ok) {
    return { indexed: false };
  }

  let extJob = await extCreateResp.json();
  const extJobId: string = extJob.job_id;

  // Poll up to ~20s for Milestone 3 extraction completion if queued
  if (extJob.status !== "completed") {
    for (let attempt = 0; attempt < 30; attempt++) {
      if (extJob.status === "failed" || extJob.status === "cancelled") {
        return { indexed: false };
      }
      await new Promise((resolve) => setTimeout(resolve, 650));
      const pollResp = await callAiBackend(
        `/api/v1/extraction/jobs/${encodeURIComponent(extJobId)}`,
        { token: options.token, method: "GET", timeoutMs: 10000 }
      );
      if (!pollResp.ok) break;
      extJob = await pollResp.json();
      if (extJob.status === "completed") break;
    }
  }

  if (extJob.status !== "completed") {
    return { indexed: false, pending: true };
  }

  // 4. Trigger Milestone 4 structured document intelligence
  const intelResp = await callAiBackend("/api/v1/intelligence/jobs", {
    token: options.token,
    method: "POST",
    contentType: "application/json",
    body: JSON.stringify({
      extraction_job_id: extJobId,
      mongo_resource_id: resourceId,
    }),
    timeoutMs: 45000,
  });
  if (!intelResp.ok) {
    return { indexed: false };
  }

  const finalKnowledgeResp = await callAiBackend(
    `/api/v1/intelligence/documents/by-resource/${encodeURIComponent(resourceId)}`,
    { token: options.token, method: "GET", timeoutMs: 12000 }
  );
  if (finalKnowledgeResp.ok) {
    const knowledge = await finalKnowledgeResp.json();
    await syncKnowledgeToMongo(resourceId, knowledge);
    return { indexed: true, knowledge };
  }

  return { indexed: true };
}
