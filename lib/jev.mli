type t
type intent = Active_work | Unsupported

type error =
  | Invalid_question
  | Timeout
  | Connection
  | Http of int
  | Invalid_response

val from_environment : unit -> t option
val classify : t -> string -> (intent, error) result
