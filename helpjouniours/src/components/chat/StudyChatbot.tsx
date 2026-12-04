"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  Bot,
  Send,
  Sparkles,
  BookOpen,
  FileText,
  HelpCircle,
  Loader2,
  ExternalLink,
  Database,
  RefreshCw,
  ArrowDown,
} from "lucide-react";
import { SignInButton } from "@clerk/nextjs";
import { useAuth } from "@/hooks/use-auth";
import { cn } from "@/lib/utils";

export interface ChatResourceOption {
  _id: string;
  title: string;
  subject?: string;
  university?: string;
  type?: string;
  year?: number;
}

export interface ChatCitationItem {
  document_id?: string | null;
  mongo_resource_id: string;
  document_title?: string | null;
  subject_name?: string | null;
  page_number?: number | null;
  evidence_text?: string | null;
  match_type: "document_intelligence" | "extraction_result" | "catalog_match";
}

export interface ChatConceptItem {
  concept_id: string;
  name: string;
  concept_type: string;
  subject_name?: string | null;
}

export interface ChatQuestionItem {
  question_id: string;
  question_number?: string | null;
  question_text: string;
  marks?: number | null;
  page_number?: number | null;
}

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: ChatCitationItem[];
  relatedConcepts?: ChatConceptItem[];
  practiceQuestions?: ChatQuestionItem[];
  cacheHit?: boolean;
  documentIndexed?: boolean;
  modelName?: string;
  error?: string;
}

function renderInlineSegments(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={idx} className="font-bold">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={idx}
          className="border border-border bg-muted px-1 py-0.5 font-mono text-[11px] [overflow-wrap:anywhere]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

function SafeFormattedAnswer({ text }: { text: string }) {
  const lines = text.split("\n");
  return (
    <div className="space-y-1.5 text-sm leading-relaxed [overflow-wrap:anywhere]">
      {lines.map((rawLine, idx) => {
        const line = rawLine.trim();
        if (!line) {
          return <div key={idx} className="h-1" />;
        }
        if (line.startsWith("### ") || line.startsWith("## ") || line.startsWith("# ")) {
          const cleanHeading = line.replace(/^#{1,3}\s+/, "");
          return (
            <p key={idx} className="pt-1 font-mono text-xs font-bold uppercase tracking-wider">
              {cleanHeading}
            </p>
          );
        }
        if (line.startsWith("- ") || line.startsWith("* ")) {
          return (
            <div key={idx} className="flex gap-2 pl-1 min-w-0">
              <span className="font-mono text-xs font-bold shrink-0">-&gt;</span>
              <span className="min-w-0 flex-1">{renderInlineSegments(line.slice(2))}</span>
            </div>
          );
        }
        return <p key={idx}>{renderInlineSegments(line)}</p>;
      })}
    </div>
  );
}

const STARTER_PROMPTS_GLOBAL = [
  "Explain key exam concepts from our Operating Systems resources",
  "What important PYQ topics should I revise first?",
  "Summarize Banker's Algorithm with safe-sequence steps",
];

const STARTER_PROMPTS_DOC = [
  "Summarize the main concepts and formulas in this document",
  "List the important exam questions and how to answer them",
  "Explain prerequisite concepts needed to understand this paper",
];

export function StudyChatbot({
  variant = "page",
  defaultResource = null,
}: {
  variant?: "page" | "widget";
  defaultResource?: ChatResourceOption | null;
}) {
  const { user, isClerkLoaded } = useAuth();
  const [selectedResourceId, setSelectedResourceId] = useState<string>(
    defaultResource?._id || ""
  );
  const [resourceOptions, setResourceOptions] = useState<ChatResourceOption[]>(
    defaultResource ? [defaultResource] : []
  );
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [isSending, setIsSending] = useState(false);
  const [showScrollBottom, setShowScrollBottom] = useState(false);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const shouldStickToBottomRef = useRef<boolean>(true);

  useEffect(() => {
    if (defaultResource?._id) {
      setSelectedResourceId(defaultResource._id);
      setResourceOptions((prev) =>
        prev.some((r) => r._id === defaultResource._id) ? prev : [defaultResource, ...prev]
      );
    }
  }, [defaultResource]);

  useEffect(() => {
    let active = true;
    fetch("/api/resources?sort=popular")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!active || !data?.resources) return;
        const fetched: ChatResourceOption[] = data.resources.map((r: any) => ({
          _id: String(r._id),
          title: String(r.title || "Untitled Resource"),
          subject: r.subject,
          university: r.university,
          type: r.type,
          year: r.year,
        }));
        setResourceOptions((prev) => {
          const map = new Map<string, ChatResourceOption>();
          for (const item of prev) map.set(item._id, item);
          for (const item of fetched) map.set(item._id, item);
          return Array.from(map.values());
        });
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const scrollToBottom = (smooth = false) => {
    const el = scrollRef.current;
    if (!el) return;
    requestAnimationFrame(() => {
      if (!scrollRef.current) return;
      scrollRef.current.scrollTo({
        top: scrollRef.current.scrollHeight,
        behavior: smooth ? "smooth" : "auto",
      });
      shouldStickToBottomRef.current = true;
      setShowScrollBottom(false);
    });
  };

  useEffect(() => {
    if (shouldStickToBottomRef.current) {
      scrollToBottom(false);
    }
  }, [messages, isSending]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const nearBottom = distanceFromBottom <= 72;
    shouldStickToBottomRef.current = nearBottom;
    setShowScrollBottom(!nearBottom && el.scrollHeight > el.clientHeight + 40);
  };

  const activeResource = useMemo(
    () => resourceOptions.find((r) => r._id === selectedResourceId) || null,
    [resourceOptions, selectedResourceId]
  );

  const starterPrompts = activeResource ? STARTER_PROMPTS_DOC : STARTER_PROMPTS_GLOBAL;

  async function sendQuestion(questionText?: string) {
    const prompt = (questionText ?? input).trim();
    if (!prompt || isSending || !user) return;

    const userMsg: ChatMessage = {
      id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: "user",
      content: prompt,
    };

    const nextHistory = messages
      .filter((m) => !m.error)
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.content }));

    shouldStickToBottomRef.current = true;
    setMessages((prev) => [...prev, userMsg]);
    if (!questionText) setInput("");
    setIsSending(true);

    try {
      const response = await fetch("/api/ai/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: prompt,
          resourceId: selectedResourceId || undefined,
          history: nextHistory,
          autoIndex: true,
        }),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data?.success) {
        setMessages((prev) => [
          ...prev,
          {
            id: `e-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
            role: "assistant",
            content:
              data?.error ||
              "Study AI could not process this request right now. Please try again.",
            error: "request_failed",
          },
        ]);
        return;
      }

      setMessages((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role: "assistant",
          content: data.answer,
          citations: data.citations || [],
          relatedConcepts: data.related_concepts || [],
          practiceQuestions: data.practice_questions || [],
          cacheHit: Boolean(data.cache_hit),
          documentIndexed: Boolean(data.document_indexed),
          modelName: data.model_name || "gemini-2.5-flash",
        },
      ]);
    } catch {
      setMessages((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role: "assistant",
          content:
            "Network error reaching HelpJuniors Study AI. Check that both Next.js and FastAPI services are running.",
          error: "network_error",
        },
      ]);
    } finally {
      setIsSending(false);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
  }

  return (
    <div
      className={cn(
        "relative flex flex-col overflow-hidden border-2 border-foreground bg-card text-foreground",
        variant === "widget"
          ? "h-[min(520px,calc(100dvh-8.5rem))] min-h-[300px]"
          : "h-[min(680px,calc(100dvh-15rem))] min-h-[440px]"
      )}
    >
      {/* Scope bar (pinned top) */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b-2 border-foreground bg-muted/40 px-3 py-2.5">
        <div className="flex items-center gap-2 min-w-0 flex-1">
          <Database className="h-3.5 w-3.5 shrink-0" />
          <label className="sr-only" htmlFor={`chat-resource-select-${variant}`}>
            Study Resource Context
          </label>
          <select
            id={`chat-resource-select-${variant}`}
            value={selectedResourceId}
            onChange={(e) => setSelectedResourceId(e.target.value)}
            className="w-full min-w-0 truncate border border-foreground bg-background px-2 py-1 font-mono text-[11px] uppercase focus:outline-none"
          >
            <option value="">All Approved HelpJuniors Resources</option>
            {resourceOptions.map((res) => (
              <option key={res._id} value={res._id}>
                {res.title} {res.subject ? `(${res.subject})` : ""}
              </option>
            ))}
          </select>
        </div>
        {messages.length > 0 && (
          <button
            type="button"
            onClick={() => {
              setMessages([]);
              setShowScrollBottom(false);
              shouldStickToBottomRef.current = true;
            }}
            className="shrink-0 inline-flex items-center gap-1 border border-foreground bg-background px-2 py-1 font-mono text-[10px] font-bold uppercase hover:bg-foreground hover:text-background cursor-pointer"
          >
            <RefreshCw className="h-3 w-3" />
            Clear
          </button>
        )}
      </div>

      {/* Scrollable messages region: strictly min-h-0 flex-1 + overscroll-y-contain prevents scroll freeze/chaining */}
      <div className="relative min-h-0 flex-1 flex flex-col">
        <div
          ref={scrollRef}
          onScroll={handleScroll}
          tabIndex={0}
          className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-y-contain p-4 space-y-4 focus:outline-none"
          style={{ WebkitOverflowScrolling: "touch" }}
        >
          {!isClerkLoaded ? (
            <div className="flex h-full items-center justify-center py-12 font-mono text-xs uppercase text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              Checking session...
            </div>
          ) : !user ? (
            <div className="flex flex-col items-center justify-center gap-4 border-2 border-dashed border-foreground bg-muted/20 p-6 text-center">
              <Bot className="h-8 w-8" />
              <div className="space-y-1">
                <p className="font-mono text-xs font-bold uppercase tracking-wider">
                  Sign In To Use Study AI
                </p>
                <p className="text-xs text-muted-foreground max-w-sm">
                  Ask questions grounded in moderator-approved PYQs, lecture notes, concepts, and
                  exam citations.
                </p>
              </div>
              <SignInButton mode="modal">
                <button
                  type="button"
                  className="border-2 border-foreground bg-foreground px-4 py-2 font-mono text-xs font-bold uppercase tracking-wider text-background transition-colors hover:bg-background hover:text-foreground cursor-pointer"
                >
                  Sign In With HelpJuniors
                </button>
              </SignInButton>
            </div>
          ) : messages.length === 0 ? (
            <div className="space-y-4">
              <div className="border border-foreground bg-muted/30 p-3.5">
                <div className="flex items-center gap-2 font-mono text-xs font-bold uppercase min-w-0">
                  <Sparkles className="h-3.5 w-3.5 shrink-0" />
                  <span className="truncate">
                    {activeResource
                      ? `Focused On: ${activeResource.title}`
                      : "HelpJuniors Document Intelligence Chatbot"}
                  </span>
                </div>
                <p className="mt-1.5 text-xs text-muted-foreground leading-relaxed">
                  {activeResource
                    ? "Ask about definitions, formulas, exam questions, or page-by-page concepts from this resource."
                    : "Ask across indexed PYQs, syllabus topics, and study notes, or select a specific resource above."}
                </p>
              </div>

              <div className="space-y-2">
                <p className="font-mono text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                  Try Asking
                </p>
                <div className="flex flex-col gap-2">
                  {starterPrompts.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      disabled={isSending}
                      onClick={() => sendQuestion(prompt)}
                      className="border border-foreground bg-background px-3 py-2 text-left font-mono text-xs transition-colors hover:bg-foreground hover:text-background disabled:opacity-50 cursor-pointer"
                    >
                      -&gt; {prompt}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            messages.map((msg) => (
              <div
                key={msg.id}
                className={cn(
                  "flex flex-col gap-2 min-w-0",
                  msg.role === "user" ? "items-end" : "items-start"
                )}
              >
                <div
                  className={cn(
                    "max-w-[92%] min-w-0 overflow-hidden border-2 border-foreground p-3",
                    msg.role === "user"
                      ? "bg-foreground text-background"
                      : msg.error
                        ? "bg-destructive/10 text-foreground"
                        : "bg-background text-foreground shadow-[3px_3px_0px_0px_currentColor]"
                  )}
                >
                  <div className="mb-1 flex items-center justify-between gap-3 font-mono text-[10px] uppercase opacity-75">
                    <span className="font-bold">
                      {msg.role === "user" ? "You" : "Study AI"}
                    </span>
                    {msg.role === "assistant" && !msg.error && (
                      <span className="truncate">
                        {msg.cacheHit ? "Cached" : msg.modelName || "Gemini"}{" "}
                        {msg.documentIndexed ? "· Grounded" : ""}
                      </span>
                    )}
                  </div>

                  {msg.role === "user" ? (
                    <p className="text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
                      {msg.content}
                    </p>
                  ) : (
                    <SafeFormattedAnswer text={msg.content} />
                  )}

                  {/* Citations */}
                  {msg.citations && msg.citations.length > 0 && (
                    <div className="mt-3 border-t border-border pt-2.5 space-y-1.5">
                      <p className="flex items-center gap-1 font-mono text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                        <FileText className="h-3 w-3 shrink-0" />
                        Sources &amp; Page Provenance
                      </p>
                      <div className="space-y-1.5">
                        {msg.citations.slice(0, 4).map((cit, i) => (
                          <Link
                            key={`${cit.mongo_resource_id}-${cit.page_number ?? i}-${i}`}
                            href={`/resources/${cit.mongo_resource_id}`}
                            className="block border border-border bg-muted/30 p-2 text-xs hover:border-foreground"
                          >
                            <div className="flex items-center justify-between gap-2 font-mono text-[10px] font-bold uppercase">
                              <span className="truncate min-w-0">
                                {cit.document_title || "Approved Resource"}
                              </span>
                              <span className="inline-flex items-center gap-1 shrink-0">
                                {cit.page_number ? `p.${cit.page_number}` : "Catalog"}
                                <ExternalLink className="h-2.5 w-2.5" />
                              </span>
                            </div>
                            {cit.evidence_text && (
                              <p className="mt-1 line-clamp-2 text-[11px] text-muted-foreground [overflow-wrap:anywhere]">
                                {cit.evidence_text}
                              </p>
                            )}
                          </Link>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Related Concepts */}
                  {msg.relatedConcepts && msg.relatedConcepts.length > 0 && (
                    <div className="mt-3 border-t border-border pt-2.5">
                      <p className="mb-1.5 flex items-center gap-1 font-mono text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                        <BookOpen className="h-3 w-3 shrink-0" />
                        Related Concepts (Click To Explore)
                      </p>
                      <div className="flex flex-wrap gap-1.5">
                        {msg.relatedConcepts.slice(0, 6).map((c) => (
                          <button
                            key={c.concept_id}
                            type="button"
                            disabled={isSending}
                            onClick={() =>
                              sendQuestion(`Explain "${c.name}" clearly with exam tips.`)
                            }
                            className="border border-foreground bg-muted/40 px-2 py-0.5 font-mono text-[10px] font-bold uppercase hover:bg-foreground hover:text-background disabled:opacity-50 cursor-pointer"
                          >
                            {c.name}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Practice Questions */}
                  {msg.practiceQuestions && msg.practiceQuestions.length > 0 && (
                    <div className="mt-3 border-t border-border pt-2.5 space-y-1.5">
                      <p className="flex items-center gap-1 font-mono text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                        <HelpCircle className="h-3 w-3 shrink-0" />
                        Extracted PYQ / Practice Questions
                      </p>
                      <div className="space-y-1">
                        {msg.practiceQuestions.slice(0, 3).map((q) => (
                          <button
                            key={q.question_id}
                            type="button"
                            disabled={isSending}
                            onClick={() =>
                              sendQuestion(`Solve step-by-step: ${q.question_text}`)
                            }
                            className="block w-full border border-border bg-muted/20 p-2 text-left text-[11px] [overflow-wrap:anywhere] hover:border-foreground disabled:opacity-50 cursor-pointer"
                          >
                            <span className="font-mono font-bold uppercase mr-1.5">
                              {q.question_number || "Q"}
                              {q.marks ? ` (${q.marks}M)` : ""}:
                            </span>
                            <span>{q.question_text}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            ))
          )}

          {isSending && (
            <div className="flex items-center gap-2 border-2 border-foreground bg-muted/30 px-3 py-2 font-mono text-xs uppercase">
              <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
              <span>Searching concepts &amp; generating grounded answer...</span>
            </div>
          )}
        </div>

        {showScrollBottom && (
          <button
            type="button"
            onClick={() => scrollToBottom(true)}
            aria-label="Scroll to latest message"
            className="absolute bottom-3 right-4 z-10 inline-flex items-center gap-1 border-2 border-foreground bg-background px-2.5 py-1 font-mono text-[10px] font-bold uppercase shadow-[2px_2px_0px_0px_currentColor] hover:bg-foreground hover:text-background cursor-pointer"
          >
            <ArrowDown className="h-3 w-3" />
            Latest
          </button>
        )}
      </div>

      {/* Input form (pinned bottom) */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          sendQuestion();
        }}
        className="shrink-0 flex gap-2 border-t-2 border-foreground bg-background p-3"
      >
        <input
          ref={inputRef}
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={!user || isSending}
          placeholder={
            user
              ? activeResource
                ? `Ask about ${activeResource.title}...`
                : "Ask about any PYQ, concept, or syllabus topic..."
              : "Sign in above to ask Study AI..."
          }
          className="min-w-0 flex-1 border-2 border-foreground bg-background px-3 py-2 text-sm focus:outline-none disabled:opacity-50"
        />
        <button
          type="submit"
          disabled={!user || isSending || !input.trim()}
          className="shrink-0 inline-flex items-center gap-1.5 border-2 border-foreground bg-foreground px-4 py-2 font-mono text-xs font-bold uppercase tracking-wider text-background transition-colors hover:bg-background hover:text-foreground disabled:opacity-50 cursor-pointer"
        >
          <Send className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Ask</span>
        </button>
      </form>
    </div>
  );
}
