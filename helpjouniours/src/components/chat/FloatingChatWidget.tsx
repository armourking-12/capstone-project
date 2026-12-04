"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Bot, Maximize2, X } from "lucide-react";
import { ROUTES } from "@/lib/constants";
import { ChatResourceOption, StudyChatbot } from "./StudyChatbot";

export function FloatingChatWidget() {
  const pathname = usePathname();
  const [isOpen, setIsOpen] = useState(false);
  const [scopedResource, setScopedResource] = useState<ChatResourceOption | null>(null);

  useEffect(() => {
    const handler = (event: Event) => {
      const custom = event as CustomEvent<{ resource?: ChatResourceOption }>;
      if (custom.detail?.resource) {
        setScopedResource(custom.detail.resource);
      }
      setIsOpen(true);
    };
    window.addEventListener("helpjuniors:open-chat", handler);
    return () => window.removeEventListener("helpjuniors:open-chat", handler);
  }, []);

  // Avoid duplicate widget on the dedicated /chat workspace
  if (pathname === ROUTES.chat) {
    return null;
  }

  return (
    <div className="fixed bottom-4 right-4 z-50 flex flex-col items-end gap-2 max-w-[calc(100vw-2rem)]">
      {isOpen && (
        <div className="flex flex-col w-[calc(100vw-2rem)] sm:w-[440px] max-h-[calc(100dvh-5rem)] overflow-hidden border-2 border-foreground bg-background shadow-[6px_6px_0px_0px_currentColor] overscroll-contain">
          <div className="shrink-0 flex items-center justify-between border-b-2 border-foreground bg-foreground px-3 py-2 text-background">
            <div className="flex items-center gap-2 font-mono text-xs font-bold uppercase tracking-wider">
              <Bot className="h-4 w-4 shrink-0" />
              <span>HelpJuniors Study AI</span>
            </div>
            <div className="flex items-center gap-1.5">
              <Link
                href={
                  scopedResource?._id
                    ? `${ROUTES.chat}?resourceId=${encodeURIComponent(scopedResource._id)}`
                    : ROUTES.chat
                }
                onClick={() => setIsOpen(false)}
                className="p-1 hover:bg-background hover:text-foreground"
                title="Open full Study AI workspace"
                aria-label="Open full Study AI workspace"
              >
                <Maximize2 className="h-3.5 w-3.5" />
              </Link>
              <button
                type="button"
                onClick={() => setIsOpen(false)}
                className="p-1 hover:bg-background hover:text-foreground cursor-pointer"
                aria-label="Close Study AI chat"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          <StudyChatbot variant="widget" defaultResource={scopedResource} />
        </div>
      )}

      <button
        type="button"
        onClick={() => setIsOpen((prev) => !prev)}
        className="inline-flex items-center gap-2 border-2 border-foreground bg-foreground px-4 py-2.5 font-mono text-xs font-bold uppercase tracking-wider text-background shadow-[4px_4px_0px_0px_currentColor] transition-transform hover:-translate-y-0.5 cursor-pointer"
        aria-label="Toggle Study AI Chatbot"
      >
        <Bot className="h-4 w-4" />
        <span>{isOpen ? "Hide Study AI" : "Study AI"}</span>
      </button>
    </div>
  );
}
