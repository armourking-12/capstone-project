import { z } from "zod";

export const aiDefinitionSchema = z.object({
  term: z.string().trim().min(1).max(200),
  definition: z.string().trim().min(1).max(1500),
  pageNumber: z.number().int().min(1).max(500).optional().nullable(),
});

export const aiEquationSchema = z.object({
  rawExpression: z.string().trim().min(1).max(500),
  latex: z.string().trim().max(500).optional().nullable(),
  context: z.string().trim().max(400).optional().nullable(),
  pageNumber: z.number().int().min(1).max(500).optional().nullable(),
});

export const aiQuestionSchema = z.object({
  questionNumber: z.string().trim().max(40).optional().nullable(),
  questionText: z.string().trim().min(1).max(2000),
  answerText: z.string().trim().max(2500).optional().nullable(),
  marks: z.string().trim().max(32).optional().nullable(),
  topic: z.string().trim().max(200).optional().nullable(),
  pageNumber: z.number().int().min(1).max(500).optional().nullable(),
});

export const resourceAiMetadataSchema = z.object({
  summary: z.string().trim().max(3000).optional().nullable(),
  subjectCode: z.string().trim().max(64).optional().nullable(),
  language: z.string().trim().max(64).optional().nullable(),
  examinationType: z.string().trim().max(64).optional().nullable(),
  documentType: z.string().trim().max(64).optional().nullable(),
  pageCount: z.number().int().min(1).max(500).optional().nullable(),
  topics: z.array(z.string().trim().min(1).max(200)).max(50).default([]),
  subtopics: z.array(z.string().trim().min(1).max(200)).max(80).default([]),
  concepts: z.array(z.string().trim().min(1).max(200)).max(100).default([]),
  definitions: z.array(aiDefinitionSchema).max(40).default([]),
  equations: z.array(aiEquationSchema).max(30).default([]),
  questions: z.array(aiQuestionSchema).max(60).default([]),
  graphragDocumentId: z.string().trim().max(64).optional().nullable(),
  extractionStatus: z
    .enum(["none", "form_extracted", "indexed", "failed"])
    .default("form_extracted"),
  extractedAt: z.union([z.date(), z.string()]).optional().nullable(),
});

export type ResourceAiMetadata = z.infer<typeof resourceAiMetadataSchema>;

function normalizeNullablePage(val: unknown): number | undefined {
  if (typeof val === "number" && Number.isFinite(val) && val >= 1) {
    return Math.min(500, Math.floor(val));
  }
  return undefined;
}

function cleanStringArray(val: unknown, maxLen: number, maxItems: number): string[] {
  if (!Array.isArray(val)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of val) {
    if (typeof item !== "string") continue;
    const trimmed = item.replace(/\s+/g, " ").trim().slice(0, maxLen);
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      out.push(trimmed);
    }
    if (out.length >= maxItems) break;
  }
  return out;
}

export function sanitizeResourceAiMetadata(raw: unknown): ResourceAiMetadata | null {
  if (!raw || typeof raw !== "object") return null;
  const input = raw as Record<string, unknown>;

  const candidate = {
    summary:
      typeof input.summary === "string" && input.summary.trim()
        ? input.summary.replace(/\s+/g, " ").trim().slice(0, 3000)
        : undefined,
    subjectCode:
      typeof input.subjectCode === "string" && input.subjectCode.trim()
        ? input.subjectCode.trim().slice(0, 64)
        : undefined,
    language:
      typeof input.language === "string" && input.language.trim()
        ? input.language.trim().slice(0, 64)
        : undefined,
    examinationType:
      typeof input.examinationType === "string" && input.examinationType.trim()
        ? input.examinationType.trim().slice(0, 64)
        : undefined,
    documentType:
      typeof input.documentType === "string" && input.documentType.trim()
        ? input.documentType.trim().slice(0, 64)
        : undefined,
    pageCount: normalizeNullablePage(input.pageCount),
    topics: cleanStringArray(input.topics, 200, 50),
    subtopics: cleanStringArray(input.subtopics, 200, 80),
    concepts: cleanStringArray(input.concepts, 200, 100),
    definitions: Array.isArray(input.definitions)
      ? input.definitions
          .filter((d): d is Record<string, unknown> => Boolean(d && typeof d === "object"))
          .map((d) => ({
            term: typeof d.term === "string" ? d.term.trim().slice(0, 200) : "",
            definition:
              typeof d.definition === "string" ? d.definition.trim().slice(0, 1500) : "",
            pageNumber: normalizeNullablePage(d.pageNumber),
          }))
          .filter((d) => d.term.length > 0 && d.definition.length > 0)
          .slice(0, 40)
      : [],
    equations: Array.isArray(input.equations)
      ? input.equations
          .filter((e): e is Record<string, unknown> => Boolean(e && typeof e === "object"))
          .map((e) => ({
            rawExpression:
              typeof e.rawExpression === "string" ? e.rawExpression.trim().slice(0, 500) : "",
            latex: typeof e.latex === "string" ? e.latex.trim().slice(0, 500) : undefined,
            context:
              typeof e.context === "string" ? e.context.trim().slice(0, 400) : undefined,
            pageNumber: normalizeNullablePage(e.pageNumber),
          }))
          .filter((e) => e.rawExpression.length > 0)
          .slice(0, 30)
      : [],
    questions: Array.isArray(input.questions)
      ? input.questions
          .filter((q): q is Record<string, unknown> => Boolean(q && typeof q === "object"))
          .map((q) => ({
            questionNumber:
              typeof q.questionNumber === "string" && q.questionNumber.trim()
                ? q.questionNumber.trim().slice(0, 40)
                : undefined,
            questionText:
              typeof q.questionText === "string" ? q.questionText.trim().slice(0, 2000) : "",
            answerText:
              typeof q.answerText === "string" && q.answerText.trim()
                ? q.answerText.trim().slice(0, 2500)
                : undefined,
            marks:
              q.marks !== undefined && q.marks !== null && String(q.marks).trim()
                ? String(q.marks).trim().slice(0, 32)
                : undefined,
            topic:
              typeof q.topic === "string" && q.topic.trim()
                ? q.topic.trim().slice(0, 200)
                : undefined,
            pageNumber: normalizeNullablePage(q.pageNumber),
          }))
          .filter((q) => q.questionText.length > 0)
          .slice(0, 60)
      : [],
    graphragDocumentId:
      typeof input.graphragDocumentId === "string" && input.graphragDocumentId.trim()
        ? input.graphragDocumentId.trim().slice(0, 64)
        : undefined,
    extractionStatus:
      input.extractionStatus === "indexed" ||
      input.extractionStatus === "failed" ||
      input.extractionStatus === "none"
        ? input.extractionStatus
        : "form_extracted",
    extractedAt: new Date(),
  };

  const parsed = resourceAiMetadataSchema.safeParse(candidate);
  return parsed.success ? parsed.data : null;
}

export function knowledgeToResourceAiMetadata(
  knowledge: Record<string, any>
): ResourceAiMetadata | null {
  if (!knowledge || typeof knowledge !== "object") return null;
  return sanitizeResourceAiMetadata({
    summary: knowledge.summary,
    subjectCode: knowledge.course_code,
    documentType: knowledge.document_type,
    topics: Array.isArray(knowledge.topics)
      ? knowledge.topics.map((t: any) => t?.name).filter(Boolean)
      : [],
    concepts: Array.isArray(knowledge.concepts)
      ? knowledge.concepts.map((c: any) => c?.name).filter(Boolean)
      : [],
    definitions: Array.isArray(knowledge.concepts)
      ? knowledge.concepts
          .filter((c: any) => c?.canonical_summary || c?.evidence_text)
          .map((c: any) => ({
            term: c.name,
            definition: c.canonical_summary || c.evidence_text,
            pageNumber: c.page_number,
          }))
      : [],
    questions: Array.isArray(knowledge.questions)
      ? knowledge.questions.map((q: any) => ({
          questionNumber: q.question_number,
          questionText: q.question_text,
          answerText: q.answer_text,
          marks: q.marks !== undefined && q.marks !== null ? String(q.marks) : undefined,
          pageNumber: q.page_number,
        }))
      : [],
    graphragDocumentId: knowledge.document_id,
    extractionStatus: "indexed",
  });
}
