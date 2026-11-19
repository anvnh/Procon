// Small JSON transport for the solver. No external build dependencies.
#pragma once
#include <cctype>
#include <cmath>
#include <cstdlib>
#include <iomanip>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <variant>
#include <vector>

namespace hexudon {
struct Json {
    using Array = std::vector<Json>;
    using Object = std::map<std::string, Json>;
    std::variant<std::nullptr_t, bool, double, std::string, Array, Object>
        value;
    Json() : value(nullptr) {}
    Json(bool x) : value(x) {}
    Json(int x) : value(double(x)) {}
    Json(double x) : value(x) {}
    Json(const char *x) : value(std::string(x)) {}
    Json(std::string x) : value(std::move(x)) {}
    Json(Array x) : value(std::move(x)) {}
    Json(Object x) : value(std::move(x)) {}
    const Array &array() const { return std::get<Array>(value); }
    const Object &object() const { return std::get<Object>(value); }
    const std::string &str() const { return std::get<std::string>(value); }
    double number() const { return std::get<double>(value); }
    int integer() const {
        double n = number();
        if (!std::isfinite(n) || n < -2147483648.0 || n > 2147483647.0 ||
            n != std::floor(n))
            throw std::runtime_error("Expected 32-bit integer");
        return int(n);
    }
    bool contains(const std::string &k) const { return object().count(k) != 0; }
    const Json &at(const std::string &k) const { return object().at(k); }
    std::string dump() const {
        std::ostringstream out;
        if (std::holds_alternative<std::nullptr_t>(value))
            out << "null";
        else if (auto p = std::get_if<bool>(&value))
            out << (*p ? "true" : "false");
        else if (auto p = std::get_if<double>(&value)) {
            if (!std::isfinite(*p))
                throw std::runtime_error("Non-finite JSON number");
            out << std::setprecision(17) << *p;
        } else if (auto p = std::get_if<std::string>(&value)) {
            out << '"';
            for (unsigned char c : *p) {
                if (c == '"' || c == '\\')
                    out << '\\' << c;
                else if (c < 32)
                    out << "\\u00" << "0123456789abcdef"[c >> 4]
                        << "0123456789abcdef"[c & 15];
                else
                    out << c;
            }
            out << '"';
        } else if (auto p = std::get_if<Array>(&value)) {
            out << '[';
            for (size_t i = 0; i < p->size(); ++i) {
                if (i)
                    out << ',';
                out << (*p)[i].dump();
            }
            out << ']';
        } else {
            out << '{';
            bool first = true;
            for (const auto &[k, v] : object()) {
                if (!first)
                    out << ',';
                first = false;
                out << Json(k).dump() << ':' << v.dump();
            }
            out << '}';
        }
        return out.str();
    }
};

class JsonParser {
    const std::string &text;
    size_t pos = 0;
    void ws() {
        while (pos < text.size() &&
               std::isspace(static_cast<unsigned char>(text[pos])))
            ++pos;
    }
    char take() {
        if (pos >= text.size())
            throw std::runtime_error("Unexpected JSON end");
        return text[pos++];
    }
    void expect(char c) {
        if (take() != c)
            throw std::runtime_error("Invalid JSON punctuation");
    }
    unsigned hex4() {
        unsigned n = 0;
        for (int i = 0; i < 4; ++i) {
            char c = take();
            unsigned d;
            if (c >= '0' && c <= '9')
                d = c - '0';
            else if (c >= 'a' && c <= 'f')
                d = c - 'a' + 10;
            else if (c >= 'A' && c <= 'F')
                d = c - 'A' + 10;
            else
                throw std::runtime_error("Invalid JSON unicode escape");
            n = n * 16 + d;
        }
        return n;
    }
    static void utf8(std::string &out, unsigned n) {
        if (n <= 0x7f)
            out += char(n);
        else if (n <= 0x7ff) {
            out += char(0xc0 | (n >> 6));
            out += char(0x80 | (n & 63));
        } else if (n <= 0xffff) {
            out += char(0xe0 | (n >> 12));
            out += char(0x80 | ((n >> 6) & 63));
            out += char(0x80 | (n & 63));
        } else {
            out += char(0xf0 | (n >> 18));
            out += char(0x80 | ((n >> 12) & 63));
            out += char(0x80 | ((n >> 6) & 63));
            out += char(0x80 | (n & 63));
        }
    }
    std::string string() {
        expect('"');
        std::string out;
        while (true) {
            char c = take();
            if (c == '"')
                return out;
            if (static_cast<unsigned char>(c) < 32)
                throw std::runtime_error("Control character in JSON string");
            if (c != '\\') {
                out += c;
                continue;
            }
            switch (take()) {
            case '"':
                out += '"';
                break;
            case '\\':
                out += '\\';
                break;
            case '/':
                out += '/';
                break;
            case 'b':
                out += '\b';
                break;
            case 'f':
                out += '\f';
                break;
            case 'n':
                out += '\n';
                break;
            case 'r':
                out += '\r';
                break;
            case 't':
                out += '\t';
                break;
            case 'u': {
                unsigned n = hex4();
                if (n >= 0xd800 && n <= 0xdbff) {
                    expect('\\');
                    expect('u');
                    unsigned low = hex4();
                    if (low < 0xdc00 || low > 0xdfff)
                        throw std::runtime_error("Invalid unicode surrogate");
                    n = 0x10000 + ((n - 0xd800) << 10) + low - 0xdc00;
                } else if (n >= 0xdc00 && n <= 0xdfff)
                    throw std::runtime_error("Invalid unicode surrogate");
                utf8(out, n);
                break;
            }
            default:
                throw std::runtime_error("Invalid JSON escape");
            }
        }
    }
    Json read(int depth) {
        if (depth > 64)
            throw std::runtime_error("JSON nesting limit");
        ws();
        if (pos == text.size())
            throw std::runtime_error("Empty JSON value");
        char c = text[pos];
        if (c == '"')
            return string();
        if (c == '{') {
            ++pos;
            ws();
            Json::Object out;
            if (pos < text.size() && text[pos] == '}') {
                ++pos;
                return out;
            }
            while (true) {
                ws();
                auto key = string();
                ws();
                expect(':');
                auto val = read(depth + 1);
                if (!out.emplace(key, std::move(val)).second)
                    throw std::runtime_error("Duplicate JSON key");
                ws();
                c = take();
                if (c == '}')
                    return out;
                if (c != ',')
                    throw std::runtime_error("Invalid JSON object");
            }
        }
        if (c == '[') {
            ++pos;
            ws();
            Json::Array out;
            if (pos < text.size() && text[pos] == ']') {
                ++pos;
                return out;
            }
            while (true) {
                out.push_back(read(depth + 1));
                ws();
                c = take();
                if (c == ']')
                    return out;
                if (c != ',')
                    throw std::runtime_error("Invalid JSON array");
            }
        }
        for (const std::string word : {"true", "false", "null"}) {
            if (text.compare(pos, word.size(), word) == 0) {
                pos += word.size();
                if (word == "null")
                    return Json();
                return Json(word == "true");
            }
        }
        size_t start = pos;
        if (text[pos] == '-')
            ++pos;
        if (pos >= text.size() ||
            !std::isdigit(static_cast<unsigned char>(text[pos])))
            throw std::runtime_error("Invalid JSON number");
        if (text[pos] == '0')
            ++pos;
        else
            while (pos < text.size() &&
                   std::isdigit(static_cast<unsigned char>(text[pos])))
                ++pos;
        if (pos < text.size() && text[pos] == '.') {
            ++pos;
            size_t first = pos;
            while (pos < text.size() &&
                   std::isdigit(static_cast<unsigned char>(text[pos])))
                ++pos;
            if (pos == first)
                throw std::runtime_error("Invalid JSON fraction");
        }
        if (pos < text.size() && (text[pos] == 'e' || text[pos] == 'E')) {
            ++pos;
            if (pos < text.size() && (text[pos] == '+' || text[pos] == '-'))
                ++pos;
            size_t first = pos;
            while (pos < text.size() &&
                   std::isdigit(static_cast<unsigned char>(text[pos])))
                ++pos;
            if (pos == first)
                throw std::runtime_error("Invalid JSON exponent");
        }
        double n = std::stod(text.substr(start, pos - start));
        if (!std::isfinite(n))
            throw std::runtime_error("Non-finite JSON number");
        return n;
    }

  public:
    explicit JsonParser(const std::string &s) : text(s) {}
    Json parse() {
        auto result = read(0);
        ws();
        if (pos != text.size())
            throw std::runtime_error("Trailing JSON data");
        return result;
    }
};
} // namespace hexudon
