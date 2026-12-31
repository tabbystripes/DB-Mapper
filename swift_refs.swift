// Parse supplied text only. Do not build the project, expand macros or load modules.
import Foundation
import SwiftParser
import SwiftSyntax

struct Names: Encodable {
    var definitions = Set<String>()
    var uses = Set<String>()
}

final class Symbols: SyntaxVisitor {
    var names = Names()

    // Only file-scope types visible to other source files are candidates.
    override func visit(_ node: CodeBlockItemSyntax) -> SyntaxVisitorContinueKind {
        if node.parent?.parent?.is(SourceFileSyntax.self) == true,
           let type = node.item.asProtocol(NamedDeclSyntax.self),
           let decl = node.item.asProtocol(WithModifiersSyntax.self),
           !decl.modifiers.contains(where: { ["private", "fileprivate"].contains($0.name.text) }),
           node.item.is(StructDeclSyntax.self) || node.item.is(EnumDeclSyntax.self) ||
           node.item.is(ClassDeclSyntax.self) || node.item.is(ProtocolDeclSyntax.self) ||
           node.item.is(ActorDeclSyntax.self) || node.item.is(TypeAliasDeclSyntax.self) {
            names.definitions.insert(type.name.text)
        }
        return .visitChildren
    }

    override func visit(_ node: IdentifierTypeSyntax) -> SyntaxVisitorContinueKind {
        names.uses.insert(node.name.text)
        return .visitChildren
    }

    override func visit(_ node: DeclReferenceExprSyntax) -> SyntaxVisitorContinueKind {
        if node.baseName.text.first?.isUppercase == true,
           node.parent?.as(MemberAccessExprSyntax.self)?.declName != node {
            names.uses.insert(node.baseName.text)
        }
        return .visitChildren
    }
}

let input = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
let result = input.map { source -> Names? in
    let file = Parser.parse(source: source)
    guard !file.hasError else { return nil }
    let visitor = Symbols(viewMode: .sourceAccurate)
    visitor.walk(file)
    return visitor.names
}
FileHandle.standardOutput.write(try JSONEncoder().encode(result))
