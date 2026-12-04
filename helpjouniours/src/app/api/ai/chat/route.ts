import { NextResponse } from "next/server";
import { auth } from "@clerk/nextjs/server";
import connectToDatabase from "@/lib/db/mongoose";
import { Resource } from "@/lib/db/models/Resource";
import { User } from "@/lib/db/models/User";
import { escapeRegex } from "@/lib/utils";
import { callAiBackend, ensureResourceIndexedInAi } from "@/lib/ai-backend";
import type { ResourceAiMetadata } from "@/lib/ai-metadata";

export const maxDuration = 60;

function toCatalogHint(resource: any) {
  const aiMeta = (resource?.aiMetadata || {}) as Partial<ResourceAiMetadata>;
  return {
    mongo_resource_id: resource._id.toString(),
    title: String(resource.title || "Untitled Resource").slice(0, 255),
    subject: resource.subject ? String(resource.subject).slice(0, 255) : null,
    university: resource.university ? String(resource.university).slice(0, 255) : null,
    resource_type: resource.type ? String(resource.type).slice(0, 64) : null,
    semester: typeof resource.semester === "number" ? resource.semester : null,
    year: typeof resource.year === "number" ? resource.year : null,
    course: resource.course ? String(resource.course).slice(0, 128) : null,
    exam_type: resource.examType ? String(resource.examType).slice(0, 64) : null,
    description: resource.description ? String(resource.description).slice(0, 1500) : null,
    tags: Array.isArray(resource.tags)
      ? resource.tags.filter((t: unknown): t is string => typeof t === "string").slice(0, 15)
      : [],
    summary: aiMeta.summary ? String(aiMeta.summary).slice(0, 3000) : null,
    subject_code: aiMeta.subjectCode ? String(aiMeta.subjectCode).slice(0, 64) : null,
    topics: Array.isArray(aiMeta.topics) ? aiMeta.topics.slice(0, 40) : [],
    subtopics: Array.isArray(aiMeta.subtopics) ? aiMeta.subtopics.slice(0, 50) : [],
    concepts: Array.isArray(aiMeta.concepts) ? aiMeta.concepts.slice(0, 60) : [],
    definitions: Array.isArray(aiMeta.definitions)
      ? aiMeta.definitions.slice(0, 25).map((d) => ({
          term: String(d.term).slice(0, 200),
          definition: String(d.definition).slice(0, 1500),
          page_number: typeof d.pageNumber === "number" ? d.pageNumber : null,
        }))
      : [],
    equations: Array.isArray(aiMeta.equations)
      ? aiMeta.equations.slice(0, 20).map((eq) => ({
          raw_expression: String(eq.rawExpression).slice(0, 500),
          latex: eq.latex ? String(eq.latex).slice(0, 500) : null,
          context: eq.context ? String(eq.context).slice(0, 400) : null,
          page_number: typeof eq.pageNumber === "number" ? eq.pageNumber : null,
        }))
      : [],
    questions: Array.isArray(aiMeta.questions)
      ? aiMeta.questions.slice(0, 40).map((q) => ({
          question_number: q.questionNumber ? String(q.questionNumber).slice(0, 40) : null,
          question_text: String(q.questionText).slice(0, 2000),
          answer_text: q.answerText ? String(q.answerText).slice(0, 2500) : null,
          marks: q.marks ? String(q.marks).slice(0, 32) : null,
          topic: q.topic ? String(q.topic).slice(0, 200) : null,
          page_number: typeof q.pageNumber === "number" ? q.pageNumber : null,
        }))
      : [],
  };
}

export async function POST(request: Request) {
  try {
    const { userId, getToken } = await auth();
    if (!userId) {
      return NextResponse.json(
        { error: "Please sign in to chat with Study AI." },
        { status: 401 }
      );
    }

    const token = await getToken();
    if (!token) {
      return NextResponse.json(
        { error: "Unable to verify active Clerk session." },
        { status: 401 }
      );
    }

    const body = await request.json();
    const message = typeof body?.message === "string" ? body.message.trim() : "";
    const resourceId =
      typeof body?.resourceId === "string" && body.resourceId.trim()
        ? body.resourceId.trim()
        : undefined;
    const subjectFilter =
      typeof body?.subjectFilter === "string" && body.subjectFilter.trim()
        ? body.subjectFilter.trim()
        : undefined;
    const history = Array.isArray(body?.history) ? body.history.slice(-8) : [];
    const autoIndex = body?.autoIndex !== false;

    if (!message || message.length > 2000) {
      return NextResponse.json(
        { error: "Message is required and must be under 2000 characters." },
        { status: 400 }
      );
    }

    await connectToDatabase();

    let catalogHints: Array<ReturnType<typeof toCatalogHint>> = [];

    if (resourceId) {
      const resource = await Resource.findById(resourceId).lean();
      if (!resource) {
        return NextResponse.json({ error: "Resource not found." }, { status: 404 });
      }

      if (resource.status !== "approved") {
        const caller = await User.findOne({ clerkId: userId }).lean();
        const isOwner =
          caller &&
          resource.uploadedBy?.userId?.toString() === caller._id.toString();
        if (!isOwner) {
          return NextResponse.json(
            { error: "This resource is not publicly available for AI chat." },
            { status: 403 }
          );
        }
      }

      if (autoIndex && resource.status === "approved") {
        try {
          await ensureResourceIndexedInAi({ resource: resource as any, token });
        } catch {
          // Non-fatal: full MongoDB aiMetadata still grounds the chat reply cleanly.
        }
      }

      const refreshedResource = (await Resource.findById(resourceId).lean()) || resource;
      catalogHints = [toCatalogHint(refreshedResource)];
    } else {
      // Search approved MongoDB resources across catalog fields + saved full aiMetadata
      const terms = message
        .split(/\s+/)
        .map((t: string) => t.replace(/[^\w+#-]/g, ""))
        .filter((t: string) => t.length >= 2)
        .slice(0, 5);

      let matchedResources: any[] = [];
      if (terms.length > 0) {
        const pattern = terms.map(escapeRegex).join("|");
        matchedResources = await Resource.find({
          status: "approved",
          $or: [
            { title: { $regex: pattern, $options: "i" } },
            { subject: { $regex: pattern, $options: "i" } },
            { course: { $regex: pattern, $options: "i" } },
            { university: { $regex: pattern, $options: "i" } },
            { description: { $regex: pattern, $options: "i" } },
            { tags: { $regex: pattern, $options: "i" } },
            { "aiMetadata.summary": { $regex: pattern, $options: "i" } },
            { "aiMetadata.topics": { $regex: pattern, $options: "i" } },
            { "aiMetadata.concepts": { $regex: pattern, $options: "i" } },
            { "aiMetadata.questions.questionText": { $regex: pattern, $options: "i" } },
          ],
        })
          .sort({ downloads: -1, views: -1, createdAt: -1 })
          .limit(6)
          .lean();
      }

      if (matchedResources.length === 0) {
        matchedResources = await Resource.find({ status: "approved" })
          .sort({ createdAt: -1, downloads: -1 })
          .limit(5)
          .lean();
      }

      catalogHints = matchedResources.map(toCatalogHint);
    }

    const aiResponse = await callAiBackend("/api/v1/chat/ask", {
      token,
      method: "POST",
      contentType: "application/json",
      body: JSON.stringify({
        message,
        mongo_resource_id: resourceId || null,
        subject_filter: subjectFilter || null,
        history: history
          .filter(
            (h: any) =>
              h &&
              (h.role === "user" || h.role === "assistant") &&
              typeof h.content === "string" &&
              h.content.trim().length > 0
          )
          .map((h: any) => ({
            role: h.role,
            content: h.content.slice(0, 4000),
          })),
        catalog_hints: catalogHints,
      }),
      timeoutMs: 45000,
    });

    const data = await aiResponse.json().catch(() => null);
    if (!aiResponse.ok) {
      return NextResponse.json(
        {
          error:
            data?.error ||
            data?.detail ||
            "Study AI backend returned an error. Please try again.",
        },
        { status: aiResponse.status }
      );
    }

    return NextResponse.json({ success: true, ...data });
  } catch (error) {
    const isNetworkError =
      error instanceof Error &&
      (error.name === "AbortError" ||
        error.name === "TimeoutError" ||
        error.message.includes("fetch failed") ||
        error.message.includes("ECONNREFUSED"));

    return NextResponse.json(
      {
        error: isNetworkError
          ? "HelpJuniors AI backend is currently unreachable. Ensure the FastAPI service is running on port 8000."
          : "Unable to complete Study AI request.",
      },
      { status: isNetworkError ? 503 : 500 }
    );
  }
}
