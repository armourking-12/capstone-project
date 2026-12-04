import { NextResponse } from "next/server";
import { GoogleGenerativeAI } from "@google/generative-ai";
import { auth } from "@clerk/nextjs/server";
import { sanitizeResourceAiMetadata } from "@/lib/ai-metadata";

export const maxDuration = 60;

const genAI = new GoogleGenerativeAI(process.env.GEMINI_API_KEY || "");

export async function POST(request: Request) {
  try {
    const { userId } = await auth();
    if (!userId) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    if (!process.env.GEMINI_API_KEY) {
      return NextResponse.json(
        { error: "Gemini API key is not configured" },
        { status: 500 }
      );
    }

    // Rate limiting (10 AI requests per minute per user)
    const now = Date.now();
    const windowMs = 60 * 1000;
    const limit = 10;
    const rateLimitMap: Map<string, { count: number; start: number }> =
      (globalThis as any).__aiRateLimitMap || new Map();
    (globalThis as any).__aiRateLimitMap = rateLimitMap;

    const record = rateLimitMap.get(userId) || { count: 0, start: now };
    if (now - record.start > windowMs) {
      record.count = 1;
      record.start = now;
    } else {
      record.count += 1;
    }
    rateLimitMap.set(userId, record);

    if (record.count > limit) {
      return NextResponse.json(
        { error: "Rate limit exceeded. Please wait a moment before extracting again." },
        { status: 429 }
      );
    }

    const body = await request.json();
    const { fileBase64, mimeType } = body;

    if (!fileBase64 || !mimeType) {
      return NextResponse.json(
        { error: "File data and mimeType are required" },
        { status: 400 }
      );
    }

    const model = genAI.getGenerativeModel({
      model: "gemini-2.5-flash",
      generationConfig: {
        responseMimeType: "application/json",
        maxOutputTokens: 8192,
        temperature: 0.1,
      },
    });

    const prompt = `
      You are an expert academic document parser for HelpJuniors.
      Analyze this academic document (exam question paper, PYQ, study notes, assignment, or lab manual).
      Return ONLY a raw JSON object (no markdown fences) matching this exact structure.
      If a piece of information cannot be determined from the document, leave strings empty "" or arrays empty [] or numbers null. NEVER invent questions, marks, or facts not in the document.

      Expected JSON Structure:
      {
        "university": "string",
        "course": "string",
        "semester": number | null,
        "subject": "string",
        "year": number | null,
        "examType": "string (MUST be one of: 'Mid-Term', 'End-Term', 'Supplementary', 'Internal', 'Practical', 'Viva', 'Debarred', 'Back', or '')",
        "title": "string (short descriptive academic title)",
        "description": "string (concise 1-2 sentence overview of the content)",
        "tags": "string (comma-separated 3-6 keywords)",
        "fullMetadata": {
          "summary": "string (detailed 2-4 sentence summary of topics, structure, and exam scope)",
          "subjectCode": "string",
          "language": "string",
          "examinationType": "string",
          "documentType": "string (PYQ | Notes | Assignment | Lab File | Practical File | Study Material)",
          "pageCount": number | null,
          "topics": ["string (main chapter/module/unit names)"],
          "subtopics": ["string (specific subtopics covered)"],
          "concepts": ["string (important technical terms, theorems, algorithms, methods)"],
          "definitions": [
            { "term": "string", "definition": "string", "pageNumber": number | null }
          ],
          "equations": [
            { "rawExpression": "string", "latex": "string | null", "context": "string | null", "pageNumber": number | null }
          ],
          "questions": [
            {
              "questionNumber": "string | null",
              "questionText": "string (exact or faithful question wording from the paper)",
              "answerText": "string | null (brief solution if present in document)",
              "marks": "string | null",
              "topic": "string | null",
              "pageNumber": number | null
            }
          ]
        }
      }
    `;

    const documentPart = {
      inlineData: {
        data: String(fileBase64).replace(/^data:(image|application)\/[\w.+-]+;base64,/, ""),
        mimeType,
      },
    };

    const result = await model.generateContent([prompt, documentPart]);
    const responseText = result.response.text();

    const cleanJsonString = responseText
      .replace(/```json/i, "")
      .replace(/```/g, "")
      .trim();

    const extractedData = JSON.parse(cleanJsonString);

    const sanitizedFullMetadata = sanitizeResourceAiMetadata({
      ...(extractedData?.fullMetadata && typeof extractedData.fullMetadata === "object"
        ? extractedData.fullMetadata
        : {}),
      summary:
        extractedData?.fullMetadata?.summary || extractedData?.description || undefined,
      examinationType:
        extractedData?.fullMetadata?.examinationType || extractedData?.examType || undefined,
      extractionStatus: "form_extracted",
    });

    return NextResponse.json({
      success: true,
      data: {
        university: extractedData.university || "",
        course: extractedData.course || "",
        semester: extractedData.semester ?? null,
        subject: extractedData.subject || "",
        year: extractedData.year ?? null,
        examType: extractedData.examType || "",
        title: extractedData.title || "",
        description: extractedData.description || "",
        tags: extractedData.tags || "",
        fullMetadata: sanitizedFullMetadata,
      },
    });
  } catch (error) {
    console.error("Gemini AI Extraction Error:", error);
    return NextResponse.json(
      { error: "Failed to extract data from document. Please try again or enter manually." },
      { status: 500 }
    );
  }
}
