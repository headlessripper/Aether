import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertCircle, RotateCcw } from "lucide-react";
import { Button } from "./ui/button";

interface Props {
  children: ReactNode;
  fallbackTitle?: string;
  onReset?: () => void;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  public state: State = {
    hasError: false,
    error: null,
  };

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    console.error("ErrorBoundary caught an error:", error, errorInfo);
  }

  public reset = () => {
    this.setState({ hasError: false, error: null });
    this.props.onReset?.();
  };

  public render() {
    if (this.state.hasError) {
      return (
        <div className="flex h-full flex-col items-center justify-center p-6 text-center">
          <div className="rounded-2xl border border-destructive/30 bg-destructive/5 p-6 max-w-md space-y-4">
            <div className="flex items-center justify-center gap-2 text-destructive font-medium">
              <AlertCircle className="size-5" />
              <span>{this.props.fallbackTitle ?? "Something went wrong"}</span>
            </div>
            <p className="text-[13px] text-muted-foreground whitespace-pre-wrap">
              {this.state.error?.message || "An unexpected error occurred while displaying this page."}
            </p>
            <div className="flex justify-center pt-2">
              <Button size="sm" variant="outline" onClick={this.reset} className="gap-2">
                <RotateCcw className="size-3.5" /> Try again
              </Button>
            </div>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
