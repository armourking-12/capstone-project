import { Sparkles } from "lucide-react";
import connectToDatabase from "@/lib/db/mongoose";
import { Resource } from "@/lib/db/models/Resource";
import { ChatResourceOption, StudyChatbot } from "@/components/chat/StudyChatbot";

export const dynamic = "force-dynamic";

export const metadata = {
  title: "Study AI Chatbot",
  description:
    "Ask HelpJuniors Study AI questions grounded in approved PYQs, lecture notes, concepts, and exam questions.",
};

export default async function StudyChatPage({
  searchParams,
}: {
  searchParams: Promise<{ resourceId?: string }>;
}) {
  const { resourceId } = await searchParams;
  let defaultResource: ChatResourceOption | null = null;

  if (resourceId) {
    try {
      await connectToDatabase();
      const resource = await Resource.findById(resourceId).lean();
      if (resource && resource.status === "approved") {
        defaultResource = {
          _id: resource._id.toString(),
          title: resource.title,
          subject: resource.subject,
          university: resource.university,
          type: resource.type,
          year: resource.year,
        };
      }
    } catch {
      defaultResource = null;
    }
  }

  return (
    <div className="mx-auto max-w-5xl px-4 py-8 sm:px-6 lg:px-8 space-y-6">
      <div className="border-2 border-foreground bg-card p-6 shadow-[4px_4px_0px_0px_currentColor]">
        <div className="flex items-center gap-2 font-mono text-xs font-bold uppercase tracking-wider text-muted-foreground">
          <Sparkles className="h-4 w-4 text-foreground" />
          <span>Milestone 4 · Grounded Document Intelligence</span>
        </div>
        <h1 className="mt-2 text-3xl font-black uppercase tracking-tight">
          HelpJuniors Study AI Chatbot
        </h1>
        <p className="mt-2 text-sm text-muted-foreground max-w-3xl">
          Ask about syllabus topics, exam formulas, or Previous Year Question Papers.
          Responses cite extracted document intelligence, page numbers, related concepts,
          and practice questions.
        </p>
      </div>

      <StudyChatbot variant="page" defaultResource={defaultResource} />
    </div>
  );
}
