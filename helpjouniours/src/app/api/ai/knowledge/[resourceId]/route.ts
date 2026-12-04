import { NextResponse } from "next/server";
import { auth } from "@clerk/nextjs/server";
import connectToDatabase from "@/lib/db/mongoose";
import { Resource } from "@/lib/db/models/Resource";
import { User } from "@/lib/db/models/User";
import { callAiBackend, ensureResourceIndexedInAi } from "@/lib/ai-backend";

export const maxDuration = 60;

async function verifyResourceAccess(resourceId: string, clerkUserId: string) {
  await connectToDatabase();
  const resource = await Resource.findById(resourceId).lean();
  if (!resource) {
    return { error: NextResponse.json({ error: "Resource not found." }, { status: 404 }) };
  }
  if (resource.status !== "approved") {
    const caller = await User.findOne({ clerkId: clerkUserId }).lean();
    const isOwner =
      caller && resource.uploadedBy?.userId?.toString() === caller._id.toString();
    if (!isOwner) {
      return {
        error: NextResponse.json({ error: "Forbidden" }, { status: 403 }),
      };
    }
  }
  return { resource };
}

export async function GET(
  _request: Request,
  { params }: { params: Promise<{ resourceId: string }> }
) {
  try {
    const { resourceId } = await params;
    const { userId, getToken } = await auth();
    if (!userId) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }
    const token = await getToken();
    if (!token) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const check = await verifyResourceAccess(resourceId, userId);
    if (check.error) return check.error;

    const resp = await callAiBackend(
      `/api/v1/intelligence/documents/by-resource/${encodeURIComponent(resourceId)}`,
      { token, method: "GET", timeoutMs: 12000 }
    );
    if (resp.status === 404) {
      return NextResponse.json({ success: true, indexed: false });
    }
    const payload = await resp.json().catch(() => null);
    if (!resp.ok) {
      return NextResponse.json(
        { error: payload?.detail || "Failed to fetch document intelligence." },
        { status: resp.status }
      );
    }

    return NextResponse.json({ success: true, indexed: true, knowledge: payload });
  } catch {
    return NextResponse.json(
      { error: "HelpJuniors AI backend is currently unreachable." },
      { status: 503 }
    );
  }
}

export async function POST(
  _request: Request,
  { params }: { params: Promise<{ resourceId: string }> }
) {
  try {
    const { resourceId } = await params;
    const { userId, getToken } = await auth();
    if (!userId) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }
    const token = await getToken();
    if (!token) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const check = await verifyResourceAccess(resourceId, userId);
    if (check.error) return check.error;

    const result = await ensureResourceIndexedInAi({
      resource: check.resource as any,
      token,
    });

    return NextResponse.json({ success: true, ...result });
  } catch {
    return NextResponse.json(
      { error: "Unable to analyze this resource with Study AI right now." },
      { status: 503 }
    );
  }
}
