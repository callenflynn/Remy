"use client";

import { ReactNode, useState } from "react";

function isSafeUrl(url: string): boolean {
  const trimmed = url.trim();
  if (!trimmed) return false;
  try {
    const parsed = new URL(trimmed);
    return ["http:", "https:", "mailto:"].includes(parsed.protocol);
  } catch {
    return false;
  }
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let buffer = "";
  let index = 0;
  let key = 0;

  function flush() {
    if (buffer) {
      nodes.push(buffer);
      buffer = "";
    }
  }

  while (index < text.length) {
    const rest = text.slice(index);

    if (rest.startsWith("`")) {
      const end = rest.indexOf("`", 1);
      if (end > 1) {
        flush();
        nodes.push(
          <code className="inline-code" key={`${keyPrefix}-code-${key++}`}>
            {rest.slice(1, end)}
          </code>,
        );
        index += end + 1;
        continue;
      }
    }

    if (rest.startsWith("**")) {
      const end = rest.indexOf("**", 2);
      if (end > 2) {
        flush();
        nodes.push(
          <strong key={`${keyPrefix}-bold-${key++}`}>
            {renderInline(rest.slice(2, end), `${keyPrefix}-b${key}`)}
          </strong>,
        );
        index += end + 2;
        continue;
      }
    }

    if (rest.startsWith("*") && !rest.startsWith("**")) {
      const end = rest.indexOf("*", 1);
      if (end > 1) {
        flush();
        nodes.push(
          <em key={`${keyPrefix}-em-${key++}`}>
            {renderInline(rest.slice(1, end), `${keyPrefix}-e${key}`)}
          </em>,
        );
        index += end + 1;
        continue;
      }
    }

    if (rest.startsWith("[")) {
      const linkMatch = /^\[([^\]]+)\]\(([^)\s]+)\)/.exec(rest);
      if (linkMatch) {
        flush();
        const label = linkMatch[1];
        const url = linkMatch[2];
        if (isSafeUrl(url)) {
          nodes.push(
            <a
              href={url}
              key={`${keyPrefix}-link-${key++}`}
              rel="noopener noreferrer"
              target="_blank"
            >
              {label}
            </a>,
          );
        } else {
          nodes.push(<span key={`${keyPrefix}-unsafe-${key++}`}>{label}</span>);
        }
        index += linkMatch[0].length;
        continue;
      }
    }

    buffer += rest[0];
    index += 1;
  }
  flush();
  return nodes;
}

export function CodeBlock({ code, language }: { code: string; language?: string }) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  async function copyCode() {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(code);
        setCopyState("copied");
      } else {
        setCopyState("failed");
      }
    } catch {
      setCopyState("failed");
    }
  }

  return (
    <div className="code-block">
      <div className="code-block-head">
        <span className="code-language">{language || "code"}</span>
        <button
          aria-label="Copy code"
          className="mini-button"
          onClick={copyCode}
          type="button"
        >
          {copyState === "copied" ? "Copied" : copyState === "failed" ? "Copy failed" : "Copy"}
        </button>
      </div>
      <pre>
        <code>{code}</code>
      </pre>
    </div>
  );
}

function isBlockStart(line: string): boolean {
  return (
    /^```/.test(line) ||
    /^#{1,6}\s+/.test(line) ||
    /^\s*[-*+]\s+/.test(line) ||
    /^\s*\d+\.\s+/.test(line) ||
    /^>\s?/.test(line) ||
    /^(-{3,}|\*{3,})$/.test(line)
  );
}

export function Markdown({ content }: { content: string }) {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;
  let key = 0;

  while (index < lines.length) {
    const line = lines[index];

    if (!line.trim()) {
      index += 1;
      continue;
    }

    const fence = /^```([A-Za-z0-9+#.-]{0,24})\s*$/.exec(line.trim());
    if (fence) {
      const codeLines: string[] = [];
      index += 1;
      while (index < lines.length && !/^```\s*$/.test(lines[index].trim())) {
        codeLines.push(lines[index]);
        index += 1;
      }
      if (index < lines.length) index += 1;
      blocks.push(
        <CodeBlock code={codeLines.join("\n")} key={`code-${key++}`} language={fence[1]} />,
      );
      continue;
    }

    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    if (heading) {
      const level = Math.min(6, Math.max(1, heading[1].length));
      const headingTag = `h${level}` as "h1" | "h2" | "h3" | "h4" | "h5" | "h6";
      const HeadingComponent = headingTag;
      blocks.push(
        <HeadingComponent className={`md-heading md-h${level}`} key={`h-${key++}`}>
          {renderInline(heading[2], `h-${key}`)}
        </HeadingComponent>,
      );
      index += 1;
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (index < lines.length && /^\s*[-*+]\s+/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*[-*+]\s+/, ""));
        index += 1;
      }
      blocks.push(
        <ul key={`ul-${key++}`}>
          {items.map((item, itemIndex) => (
            <li key={`li-${itemIndex}`}>{renderInline(item, `ul-${key}-${itemIndex}`)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (index < lines.length && /^\s*\d+\.\s+/.test(lines[index])) {
        items.push(lines[index].replace(/^\s*\d+\.\s+/, ""));
        index += 1;
      }
      blocks.push(
        <ol key={`ol-${key++}`}>
          {items.map((item, itemIndex) => (
            <li key={`oli-${itemIndex}`}>{renderInline(item, `ol-${key}-${itemIndex}`)}</li>
          ))}
        </ol>,
      );
      continue;
    }

    if (/^>\s?/.test(line)) {
      const quoteLines: string[] = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) {
        quoteLines.push(lines[index].replace(/^>\s?/, ""));
        index += 1;
      }
      blocks.push(
        <blockquote key={`quote-${key++}`}>
          {renderInline(quoteLines.join(" "), `quote-${key}`)}
        </blockquote>,
      );
      continue;
    }

    if (/^(-{3,}|\*{3,})$/.test(line.trim())) {
      blocks.push(<hr key={`hr-${key++}`} />);
      index += 1;
      continue;
    }

    const paragraph: string[] = [];
    while (index < lines.length && lines[index].trim() && !isBlockStart(lines[index])) {
      paragraph.push(lines[index]);
      index += 1;
    }
    if (paragraph.length > 0) {
      blocks.push(
        <p key={`p-${key++}`}>{renderInline(paragraph.join("\n"), `p-${key}`)}</p>,
      );
    } else {
      index += 1;
    }
  }

  return <div className="markdown">{blocks}</div>;
}
