# app/services/llm.py
from openai import AsyncOpenAI
from groq import AsyncGroq
import anthropic
from typing import AsyncGenerator
from ..config import settings


class LLMService:
    def __init__(self):
        self.provider = settings.LLM_PROVIDER
        self.model = settings.LLM_MODEL
        self.temperature = settings.LLM_TEMPERATURE
        self._client = None
        self._embedding_client = None

    def get_client(self):
        if self._client is not None:
            return self._client

        if self.provider == "openai":
            self._client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY.get_secret_value())
        elif self.provider == "groq":
            self._client = AsyncGroq(api_key=settings.GROQ_API_KEY.get_secret_value())
        elif self.provider == "anthropic":
            self._client = anthropic.AsyncAnthropic(
                api_key=settings.ANTHROPIC_API_KEY.get_secret_value()
            )
        else:
            raise ValueError(f"Unsupported LLM provider: {self.provider}")

        return self._client

    def _get_embedding_client(self) -> AsyncOpenAI:
        if self._embedding_client is None:
            self._embedding_client = AsyncOpenAI(
                api_key=settings.OPENAI_API_KEY.get_secret_value()
            )
        return self._embedding_client

    def _extract_system_and_messages(self, messages: list) -> tuple[str | None, list]:
        system_prompt = None
        filtered = []
        for msg in messages:
            if msg.get("role") == "system":
                system_prompt = msg["content"]
            else:
                filtered.append(msg)
        return system_prompt, filtered

    async def get_embedding(self, text: str, model: str = "text-embedding-3-small") -> list[float]:
        client = self._get_embedding_client()
        response = await client.embeddings.create(
            model=model,
            input=text.strip(),
        )
        return response.data[0].embedding

    async def generate(self, messages: list, max_tokens: int = 1024, **kwargs):
        """
        Non-streaming response.
        - Anthropic: returns response.content[0].text  (string)
        - OpenAI/Groq: returns the full response object so agent.py
          can access .choices[0].finish_reason and .tool_calls
        """
        client = self.get_client()

        if self.provider == "anthropic":
            system, msgs = self._extract_system_and_messages(messages)
            response = await client.messages.create(
                model=self.model,
                messages=msgs,
                system=system,
                max_tokens=max_tokens,
                temperature=self.temperature,
                **kwargs,
            )
            return response

        else:
            response = await client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                **kwargs,
            )
            return response

    async def stream_generate(
        self, messages: list, max_tokens: int = 1024, **kwargs
    ) -> AsyncGenerator:
        """
        Streaming response.
        - Anthropic: yields raw text strings
        - OpenAI/Groq: yields raw chunk objects so agent.py can access
          chunk.choices[0].delta.content and chunk.choices[0].delta.tool_calls
        """
        client = self.get_client()

        if self.provider == "anthropic":
            system, msgs = self._extract_system_and_messages(messages)
            async with client.messages.stream(
                model=self.model,
                messages=msgs,
                system=system,
                max_tokens=max_tokens,
                temperature=self.temperature,
                **kwargs,
            ) as stream:
                async for text in stream.text_stream:
                    yield text

        else:
            stream = await client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                stream=True,
                **kwargs,
            )
            async for chunk in stream:
                yield chunk


llm_service = LLMService()